"""Column plan reader: outlines, marks, sections, grid positions and level range of one plan view.

Pipeline (design §4.1)::

    view    = split_subviews(load_sheet(port, "08/33"))[0]
    reading = read_column_plan(view, port=port)         # unit = project_unit_factor(port, view)
    for column in reading.instances:
        column.mark.state, column.mark.raw              # "bound_adjacent", "KZ-1"
        column.section.b_mm, column.section.h_mm        # 700.0, 700.0; None unless the unit is proven
        column.grid.label, column.grid.offset_mm        # "1/A", (110.0, 110.0)
        column.elevation_range                          # LevelRange of the view title

Steps
-----
1. Outlines on column-role layers (``COLU``): closed polylines without arcs, loops closed
   from end-to-end LINEs (ends within 0.02 paper mm; the anchor is the smallest handle),
   and circles. Outlines inside a table (the box of one cluster of table-role lines) are
   dropped. Size: 150–2500 mm with a proven unit factor; without one, 0.75–50 paper mm
   (the same sizes drawn at 1:50–1:200). A larger outline stays only when a label beside
   it or leading into it passes the enlarged-section test of step 4 with it (700x700 at
   1:25 on a 1:100 plan is 2800 mm at the plan factor); if the label finally bound to it
   does not, its section is ``size_out_of_range`` (no millimetres, no grid offset). A
   label whose only outline within reach failed the size test is a stray with reason
   ``outline_rejected_for_size``.
2. Marks: texts that are one column-family mark (``KZ-1``, ``LZ-36``…). A mark may head a
   left-aligned stack of section, longitudinal-bar and stirrup lines (in-place section
   annotation, 33/33); the stack is part of its label.
3. Binding, in this order:
   * leader: a connected chain of at most 6 line pieces and at most 10 text heights in
     total, on a ``column_text`` layer or the label's own layer, with a free end within
     one text height of the label (and not itself inside an outline) and another free end
     inside or on an outline. A chain beyond either cap is never cut short and never
     binds, but it still counts as the label's leader for the conflict rule below, and an
     outline only such chains reach is ``ambiguous`` (``leader_exceeds_caps``). The length
     cap counts the whole chain, the shelf under the text included. Pieces join only where
     their ends meet, so a branch leaving another piece in its middle (a T fork) is not
     followed and the outline it points to stays unbound. Connected linework of more than
     64 pieces is no leader at all;
   * a label whose leader reaches one outline while it lies within 1.5 paper mm of
     another, or a leader-reached outline with a label of another mark within 1.5 paper
     mm, makes every outline involved ``ambiguous`` (``leader_and_adjacency_disagree``);
   * adjacency: label and outline are mutual nearest, the gap is at most 1.5 paper mm,
     and the runner-up outline (for the label) and runner-up label (for the outline)
     are at least twice as far and half a text height farther;
   * otherwise ``ambiguous`` (candidates within reach) or ``unlabeled``. Never a guess.
   A view with no column-family mark at all, or whose type is not a column plan, yields
   no instances: its outlines are base drawing (slab and beam plans, 07/33's YBZ plan),
   and ``reasons`` says why.
4. Section: outline size × the view's proven unit factor. The outline is an enlarged
   section drawing (截面注写, 33/33; its section is the annotation's, oriented like the
   outline, and its column stands where the drawing, enlarged about the axes crossing it,
   puts it at the plan factor: ``_in_place``) only when all of these hold:
   its own in-place annotation reads a section that does not fit it at the plan factor,
   straight or turned 90°; both sides give the same text ÷ outline ratio (within 0.5 %),
   straight or with b and h swapped; the ratio is at most 0.7 × the plan factor and is a
   structural detail scale (1:5, 1:10, 1:20, 1:25, 1:30 or 1:50 within 1 %, GB/T 50105);
   and it looks like a section drawing (reinforcement drawn inside it, or side-bar texts
   beside it). Any other disagreement keeps the measured size and flags
   ``inline_section_mismatch``, so cross-binding reports a conflict; when only the
   drawing content is missing, the reasons add ``detail_scale_1:<n>_fits_without_detail_content``.
5. Grid: nearest labelled axis of each orientation in the view itself, no farther than
   the largest labelled bay of that orientation (100 paper mm with a single labelled
   axis); signed offset of the column centre (``x`` from the vertical axis, ``y`` from
   the horizontal one). Unlabelled axes give no offset.
6. Level range: the view title's (``SubView.level_range``), named ends kept symbolic.
7. Notes containing ``此柱`` bind through their leaders (at most 6 pieces and 60 note text
   heights, on layer ``0``, the note's layer or a note/column-text layer; one note may
   reach several columns), else to a clearly nearest column; quoted, never applied.

Everything is deterministic; geometry stays in DWG world coordinates and every derived
value keeps the handles it came from. Logic that the base should own later is kept in
the "WP-A stand-ins" block below.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from .entities import Box, Entity, GridIndex, Point, box_center, box_gap, box_union, grade_fields, pad_box
from .levels import LevelEnd, LevelRange, level_name_key
from .marks import parse_mark
from .scale import UnitFactor, project_unit_factor, unit_factor
from .subviews import Axis, SubView

LOOP_TOLERANCE = 0.02            # paper mm
ADJACENT_REACH = 1.5            # paper mm
RUNNER_UP_RATIO = 2.0
RUNNER_UP_FLOOR = 0.5           # label text heights
LEADER_REACH = 1.0              # text heights
LEADER_MAX_PIECES = 6
LEADER_SEARCH_LIMIT = 64        # pieces: bigger connected linework is never a leader
MARK_LEADER_MAX_LENGTH = 10.0   # label text heights (real mark leaders: 2.3)
NOTE_LEADER_MAX_LENGTH = 60.0   # note text heights (real note leaders: up to 44)
STACK_PITCH = 2.0
MIN_SECTION_MM = 150.0
MAX_SECTION_MM = 2500.0
MIN_SECTION_PAPER_MM = 0.75     # 150 mm at 1:200
MAX_SECTION_PAPER_MM = 50.0     # 2500 mm at 1:50
SECTION_TOLERANCE_MM = 2.5
RATIO_AGREEMENT = 0.005
ENLARGED_MAX_SHARE = 0.7
DETAIL_SCALES = (5, 10, 20, 25, 30, 50)
DETAIL_SCALE_TOLERANCE = 0.01
GRID_REACH_PAPER_MM = 100.0
TABLE_CLUSTER_GAP = 2.0         # paper mm
NOTE_MARKER = "此柱"
DEFAULT_LAYER = "0"

COLUMN_ROLES = frozenset({"column"})
DETAIL_CONTENT_ROLES = frozenset({"rebar", "column_detail"})
MARK_LEADER_ROLES = frozenset({"column_text"})
NOTE_LEADER_ROLES = frozenset({"note", "column_text"})
NON_COLUMN_PLAN_TYPES = frozenset({
    "slab_plan", "beam_plan", "beam_slab_plan", "foundation_plan", "column_schedule", "table",
    "formwork", "detail", "general_notes",
})
LEADER_EXCLUDED_ROLES = frozenset({
    "axis", "axis_annotation", "column", "column_dimension", "column_hatch", "column_detail",
    "column_detail_dimension", "wall", "wall_column", "wall_column_detail_dimension", "beam",
    "beam_hidden", "hole", "stair", "table", "frame", "title_underline", "dimension",
    "elevation_mark", "raft", "foundation", "slab_bottom_bar", "slab_top_bar",
    "slab_top_bar_dimension", "rebar", "beam_annotation",
})

STATE_BOUND_LEADER = "bound_leader"
STATE_BOUND_ADJACENT = "bound_adjacent"
STATE_AMBIGUOUS = "ambiguous"
STATE_UNLABELED = "unlabeled"
BOUND_STATES = frozenset({STATE_BOUND_LEADER, STATE_BOUND_ADJACENT})

# =========================================================================== WP-A stand-ins
# Logic the base should own. The rest of this package reaches it only through the names
# in this block, so adopting a base API later replaces this block and nothing else; no
# private base name is imported.
#   rebar grade tokens ......... GRADE_CODES, GRADE_PATTERN, grade_token()
#   level order ................ LEVEL_TOLERANCE_M, JOINT_TOLERANCE_M, NamedLevel, LevelBound,
#                                RangeRelation, ordered_ends(), named_levels(), level_bounds(),
#                                relate_ranges(), relate_ends()
#   leader chains .............. _LeaderGraph

GRADE_CODES = frozenset(range(130, 140))
GRADE_SYMBOLS = "ΦφФф"
GRADE_LETTERS = "ABCD"
GRADE_PATTERN = r"%%\d{3}|[" + GRADE_SYMBOLS + r"]|[" + GRADE_LETTERS + r"]"


def grade_token(token: str) -> tuple[str, int | None, str | None]:
    """``(token, glyph code, issue)`` for a token matched by ``GRADE_PATTERN``.

    ``%%139`` gives code 139; ``Φ``/``φ`` and the ASCII fallbacks ``A``–``D`` keep the
    token with no code. A ``%%`` code outside 130–139 is not a rebar glyph (issue).
    """

    if token.startswith("%%"):
        code = int(token[2:])
        return token, code, None if code in GRADE_CODES else f"grade_code_unknown:{code}"
    return token, None, None


LEVEL_TOLERANCE_M = 0.0005
JOINT_TOLERANCE_M = 0.1


@dataclass(frozen=True, slots=True)
class NamedLevel:
    """A level name whose attached numbers agree within one scope (``主屋面`` = 22.500)."""

    name: str
    value_m: float
    handles: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class LevelBound:
    """Limits on a bare level name implied by range order: ``lo < name < hi`` (``≤`` when not open).

    ``name`` is the :func:`level_name_key`. ``contradictory``: the limits cannot all hold
    (``楼梯屋面-26.200`` together with ``30.400-楼梯屋面``); the name then counts as unknown.
    """

    name: str
    lo: float = -math.inf
    lo_open: bool = False
    hi: float = math.inf
    hi_open: bool = False
    contradictory: bool = False
    handles: tuple[str, ...] = ()

    @property
    def exact(self) -> bool:
        return False

    def tighten(self, other: LevelBound) -> LevelBound:
        lo, lo_open = max((self.lo, self.lo_open), (other.lo, other.lo_open))
        hi, hi_closed = min((self.hi, not self.hi_open), (other.hi, not other.hi_open))
        contradictory = (
            self.contradictory or other.contradictory or lo > hi + LEVEL_TOLERANCE_M
            or (abs(lo - hi) <= LEVEL_TOLERANCE_M and (lo_open or not hi_closed))
        )
        return LevelBound(self.name, lo, lo_open, hi, not hi_closed, contradictory,
                          tuple(dict.fromkeys((*self.handles, *other.handles))))


@dataclass(frozen=True, slots=True)
class RangeRelation:
    """``relation``: ``overlap``, ``disjoint``, ``undetermined`` or ``no_range``.

    ``basis`` lists the rules used: ``numeric``, ``same_name``, ``order_within_range``
    (limits on a name from range order), ``order_of_names`` (one range runs from one name
    to another), ``joint_within_0.1m`` (see :func:`relate_ranges`), ``named_level:<name>``
    (a number borrowed for a bare name), ``reversed_range_swapped``, and for a bare name
    that counts as unknown ``contradictory_order:<name>`` or ``name_with_two_numbers:<name>``.
    ``decided_by`` lists the rules without which the answer would differ (only the joint
    and borrowed numbers); a binding that depends on one is never ``high``. ``evidence``
    holds the handles of borrowed numbers.
    """

    relation: str
    basis: tuple[str, ...] = ()
    evidence: tuple[str, ...] = ()
    decided_by: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "relation": self.relation, "basis": list(self.basis), "evidence": list(self.evidence),
            "decided_by": list(self.decided_by),
        }


def ordered_ends(level: LevelRange) -> tuple[LevelEnd, LevelEnd, bool]:
    """``(lower, upper, swapped)``: two numbers written high to low are swapped; a range with a
    bare name keeps its written order, first end lower (as ``LevelRange.overlaps`` does)."""

    low, high = level.lower, level.upper
    if low.value_m is not None and high.value_m is not None and low.value_m > high.value_m + LEVEL_TOLERANCE_M:
        return high, low, True
    return low, high, False


def named_levels(ranges: Iterable[LevelRange | None]) -> dict[str, NamedLevel]:
    """Name key → number, from ends written as name + number (``主屋面（22.500）``).

    A name whose attached numbers disagree (``楼电梯屋面`` 26.20 / 31.60) is left out. The
    caller picks the scope (``cross_bind`` borrows within one drawing only).
    """

    seen: dict[str, list[tuple[float, tuple[str, ...], str]]] = {}
    for level in ranges:
        if level is None:
            continue
        for end in (level.lower, level.upper):
            if end.name and end.value_m is not None:
                seen.setdefault(level_name_key(end.name), []).append((end.value_m, level.handles, end.name))
    found: dict[str, NamedLevel] = {}
    for key, values in seen.items():
        numbers = [value for value, _, _ in values]
        if max(numbers) - min(numbers) <= LEVEL_TOLERANCE_M:
            handles = tuple(dict.fromkeys(h for _, hs, _ in values for h in hs))
            found[key] = NamedLevel(values[0][2], numbers[0], handles)
    return found


def level_bounds(ranges: Iterable[LevelRange | None]) -> dict[str, LevelBound]:
    """Limits on bare level names implied by each range's order (lower end below upper end).

    ``基础顶面 - (-0.050)`` gives 基础顶面 < -0.050. A mark is a type placed at many
    positions; each of its schedule rows applies at every one of them, so the order a row
    implies holds at the position of any instance of that mark. Ranges of different marks
    or places must not be mixed.
    """

    found: dict[str, LevelBound] = {}
    for level in ranges:
        if level is None:
            continue
        low, high, _ = ordered_ends(level)
        implied = []
        if low.value_m is None and low.name and high.value_m is not None:
            implied.append(LevelBound(level_name_key(low.name), hi=high.value_m, hi_open=True, handles=level.handles))
        if high.value_m is None and high.name and low.value_m is not None:
            implied.append(LevelBound(level_name_key(high.name), lo=low.value_m, lo_open=True, handles=level.handles))
        for bound in implied:
            found[bound.name] = found[bound.name].tighten(bound) if bound.name in found else bound
    return found


@dataclass(frozen=True, slots=True)
class _End:
    lo: float
    lo_open: bool
    hi: float
    hi_open: bool
    name: str | None
    exact: bool
    attached: bool


_UNKNOWN_END = _End(-math.inf, False, math.inf, False, None, False, False)


def _end(
    end: LevelEnd,
    named: Mapping[str, NamedLevel] | None,
    bounds: Mapping[str, LevelBound],
    basis: list[str],
    evidence: list[str],
    unknown: Mapping[str, str] | None = None,
) -> _End:
    key = level_name_key(end.name) if end.name else None
    if end.value_m is not None:
        return _End(end.value_m, False, end.value_m, False, key, True, key is not None)
    if key and unknown and key in unknown:
        basis.append(unknown[key])
        return _UNKNOWN_END
    if key and named and key in named:
        level = named[key]
        basis.append(f"named_level:{level.name}")
        evidence.extend(level.handles)
        return _End(level.value_m, False, level.value_m, False, key, True, True)
    bound = bounds.get(key) if key else None
    if bound is not None:
        return _End(bound.lo, bound.lo_open, bound.hi, bound.hi_open, key, False, False)
    return _End(-math.inf, False, math.inf, False, key, False, False)


def _names_with_two_numbers(ends: Iterable[LevelEnd]) -> set[str]:
    """Name keys written with two different numbers (``楼电梯屋面(26.20)至楼电梯屋面(31.60)``)."""

    values: dict[str, list[float]] = {}
    for end in ends:
        if end.name and end.value_m is not None:
            values.setdefault(level_name_key(end.name), []).append(end.value_m)
    return {key for key, found in values.items() if max(found) - min(found) > LEVEL_TOLERANCE_M}


def _name_order(
    ranges: Iterable[tuple[LevelEnd, LevelEnd]],
    unknown: Mapping[str, str],
) -> tuple[frozenset[tuple[str, str]], set[str]]:
    """``(lower name, upper name)`` pairs from ranges that run from one name to another, closed
    transitively, and the names caught in a cycle (contradictory order)."""

    order: set[tuple[str, str]] = set()
    for low, high in ranges:
        if not (low.name and high.name) or _is_point(low, high):
            continue
        pair = (level_name_key(low.name), level_name_key(high.name))
        if pair[0] != pair[1] and pair[0] not in unknown and pair[1] not in unknown:
            order.add(pair)
    grown = True
    while grown:
        grown = False
        for first, middle in list(order):
            for other, last in list(order):
                if middle == other and (first, last) not in order:
                    order.add((first, last))
                    grown = True
    cyclic = {first for first, last in order if first == last}
    return frozenset(pair for pair in order if pair[0] not in cyclic and pair[1] not in cyclic), cyclic


def _is_point(low: LevelEnd, high: LevelEnd) -> bool:
    """A single level: ``kind == "at"`` (one end object) or two equal numbers."""

    if low is high:
        return True
    return low.value_m is not None and high.value_m is not None and abs(high.value_m - low.value_m) <= LEVEL_TOLERANCE_M


def _joint_limit(joint: float | None) -> float:
    """Ends closer than this are one level: strictly less than the joint (0.1 m apart is two levels)."""

    return joint - LEVEL_TOLERANCE_M if joint else 0.0


def _less(
    x: _End,
    y: _End,
    basis: list[str],
    joint: float | None,
    order: frozenset[tuple[str, str]] = frozenset(),
) -> bool | None:
    """Is ``x < y`` certain (True), impossible (False) or open (None)?"""

    if x.name is not None and x.name == y.name and not (x.exact and y.exact):
        basis.append("same_name")
        return False
    if x.exact and y.exact:
        delta = y.lo - x.lo
        if LEVEL_TOLERANCE_M < delta < _joint_limit(joint) and (x.attached or y.attached):
            basis.append(f"joint_within_{joint:g}m")
            return False
        basis.append("numeric")
        return delta > LEVEL_TOLERANCE_M
    if x.name and y.name and ((x.name, y.name) in order or (y.name, x.name) in order):
        basis.append("order_of_names")
        return (x.name, y.name) in order
    tol = LEVEL_TOLERANCE_M
    basis.append("order_within_range")
    if x.hi < y.lo - tol:
        return True
    if x.hi <= y.lo + tol and (x.hi_open or y.lo_open) and not math.isinf(x.hi):
        return True
    if x.lo >= y.hi - tol:
        return False
    return None


def _longer_than(ends: Sequence[_End], length: float, known: Mapping[str, float] | None = None) -> bool:
    """False only for a range proven no longer than ``length``; an end without a number takes
    the number written with the same name in the ranges compared (``known``)."""

    low, high = (end.lo if end.exact else (known or {}).get(end.name) for end in ends)
    return not (low is not None and high is not None and high - low <= length + LEVEL_TOLERANCE_M)


def relate_ranges(
    a: LevelRange | None,
    b: LevelRange | None,
    *,
    named_a: Mapping[str, NamedLevel] | None = None,
    named_b: Mapping[str, NamedLevel] | None = None,
    bounds: Mapping[str, LevelBound] | None = None,
    joint_tolerance_m: float | None = JOINT_TOLERANCE_M,
) -> RangeRelation:
    """Three-valued overlap of a plan range ``a`` and a schedule range ``b``; touching is disjoint.

    The first step that decides wins:

    1. numbers (equal within 0.5 mm), equal names (when one of the two ends has no
       number), and order within each range (a range runs from its lower end to its
       upper end, so ``主屋面至屋面`` puts 主屋面 below 屋面), with ``bounds`` from
       sibling ranges added to the two ranges' own; two numbers written high to low are
       swapped. Two single levels overlap when they are equal (``22.500`` and
       ``主屋面(22.500)``). A bare name counts as unknown — no equal-name rule, no
       borrowed number — when the two ranges write it with two different numbers; when
       the order facts about it contradict each other, the written order of a range
       holding it is no fact either and the relation is ``undetermined``;
    2. the joint: an end of ``a`` and an end of ``b`` less than ``joint_tolerance_m``
       apart are one level when one of them is a name written with its number
       (``主屋面(22.500)`` against ``22.450``) and neither range is itself that short,
       a bare name taking the number written with the same name in the two ranges
       (``22.450 - 主屋面`` beside ``主屋面(22.500)`` is 0.05 m long). Two plain numbers
       are never joined, so a real overlap of numbers stays an overlap;
    3. only if still open: a bare name takes the number written with the same name in
       ``named_a`` (ends of ``a``) or ``named_b`` (ends of ``b``).

    ``decided_by`` names step 2 or 3 when the answer depends on it.
    """

    if a is None or b is None:
        return RangeRelation("no_range")
    a_low, a_high, a_swapped = ordered_ends(a)
    b_low, b_high, b_swapped = ordered_ends(b)
    merged = dict(bounds or {})
    for key, bound in level_bounds((a, b)).items():
        merged[key] = merged[key].tighten(bound) if key in merged else bound
    unknown = {key: f"contradictory_order:{key}" for key, bound in merged.items() if bound.contradictory}
    for key in sorted(_names_with_two_numbers((a_low, a_high, b_low, b_high))):
        unknown.setdefault(key, f"name_with_two_numbers:{key}")
    order, cyclic = _name_order(((a_low, a_high), (b_low, b_high)), unknown)
    for key in sorted(cyclic):
        unknown.setdefault(key, f"contradictory_order:{key}")
    contradicted = [
        unknown[key] for key in dict.fromkeys(
            level_name_key(end.name) for end in (a_low, a_high, b_low, b_high) if end.name and end.value_m is None
        ) if unknown.get(key, "").startswith("contradictory_order:")
    ]
    if contradicted:
        swapped = ("reversed_range_swapped",) if a_swapped or b_swapped else ()
        return RangeRelation("undetermined", (*swapped, *contradicted))
    points = _is_point(a_low, a_high) and _is_point(b_low, b_high)
    joint_rule = f"joint_within_{joint_tolerance_m:g}m" if joint_tolerance_m else None

    def attempt(names_a: Mapping[str, NamedLevel] | None, names_b: Mapping[str, NamedLevel] | None,
                joint: float | None) -> tuple[str, tuple[str, ...], tuple[str, ...]]:
        basis = ["reversed_range_swapped"] if a_swapped or b_swapped else []
        evidence: list[str] = []
        ea = [_end(end, names_a, merged, basis, evidence, unknown) for end in (a_low, a_high)]
        eb = [_end(end, names_b, merged, basis, evidence, unknown) for end in (b_low, b_high)]
        if points:
            first, second = _less(ea[0], eb[0], basis, None, order), _less(eb[0], ea[0], basis, None, order)
            if first is False and second is False:
                relation = "overlap"
            elif first or second:
                relation = "disjoint"
            else:
                relation = "undetermined"
            return relation, tuple(dict.fromkeys(basis)), tuple(dict.fromkeys(evidence))
        known = {end.name: end.lo for end in (*ea, *eb) if end.exact and end.name and end.name not in unknown}
        gate = joint if joint and _longer_than(ea, joint, known) and _longer_than(eb, joint, known) else None
        first, second = _less(ea[0], eb[1], basis, gate, order), _less(eb[0], ea[1], basis, gate, order)
        if first is False or second is False:
            relation = "disjoint"
        elif first and second:
            relation = "overlap"
        else:
            relation = "undetermined"
        return relation, tuple(dict.fromkeys(basis)), tuple(dict.fromkeys(evidence))

    plain = attempt(None, None, None)
    joined = attempt(None, None, joint_tolerance_m)
    if joined[0] != "undetermined":
        decided = (joint_rule,) if joint_rule and joined[0] != plain[0] else ()
        return RangeRelation(joined[0], joined[1], joined[2], decided)
    if named_a or named_b:
        borrowed_plain = attempt(named_a, named_b, None)
        borrowed = attempt(named_a, named_b, joint_tolerance_m)
        if borrowed[0] != "undetermined":
            decided = tuple(rule for rule in borrowed[1] if rule.startswith("named_level:"))
            if joint_rule and borrowed[0] != borrowed_plain[0]:
                decided += (joint_rule,)
            return RangeRelation(borrowed[0], borrowed[1], borrowed[2], decided)
    return RangeRelation(*joined)


def relate_ends(
    upper: LevelEnd,
    lower: LevelEnd,
    *,
    joint_tolerance_m: float | None = JOINT_TOLERANCE_M,
) -> tuple[str, str | None]:
    """``(relation, basis)`` where one segment's upper end meets the next segment's lower end.

    ``joined`` (equal numbers, the joint of :func:`relate_ranges`, or the same name),
    ``gap``, ``overlap`` or ``undetermined``.
    """

    if upper.value_m is not None and lower.value_m is not None:
        delta = lower.value_m - upper.value_m
        if abs(delta) <= LEVEL_TOLERANCE_M:
            return "joined", "numeric"
        if abs(delta) < _joint_limit(joint_tolerance_m) and (upper.name or lower.name):
            return "joined", f"joint_within_{joint_tolerance_m:g}m"
        return ("gap" if delta > 0 else "overlap"), "numeric"
    if upper.name and lower.name and level_name_key(upper.name) == level_name_key(lower.name):
        return "joined", "same_name"
    return "undetermined", None


class _LeaderGraph:
    """Line pieces that may form leaders (``accept``), joined where their ends meet."""

    def __init__(self, entities: Iterable[Entity], tol: float, accept: Callable[[Entity], bool]) -> None:
        self.tol = tol
        self.pieces: list[tuple[Point, Point, str, float]] = []
        for entity in entities:
            if entity.nested or entity.text is not None or entity.kind not in {"segment", "polyline"}:
                continue
            if entity.role in LEADER_EXCLUDED_ROLES or not accept(entity):
                continue
            for start, end in entity.segments():
                self.pieces.append((start, end, entity.handle, math.hypot(end[0] - start[0], end[1] - start[1])))
        snap = _Snap(tol)
        self.ends = [(snap.node(a), snap.node(b)) for a, b, _, _ in self.pieces]
        self.by_node: dict[int, list[int]] = {}
        for position, (a, b) in enumerate(self.ends):
            self.by_node.setdefault(a, []).append(position)
            self.by_node.setdefault(b, []).append(position)
        self.index = GridIndex([
            (min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])) for a, b, _, _ in self.pieces
        ] or [(0.0, 0.0, 0.0, 0.0)])

    def tips(
        self,
        box: Box,
        reach: float,
        inside: Callable[[Point], bool],
        *,
        max_length: float,
        max_pieces: int = LEADER_MAX_PIECES,
    ) -> list[tuple[Point, tuple[str, ...], bool]]:
        """Far ends of the leader chains whose tail is near ``box``: ``(tip, chain handles, within caps)``.

        A chain starts at a shelf (a piece lying wholly within ``reach`` of ``box``) or at
        a free line end within ``reach`` that is not inside an outline (``inside(point)``):
        an end inside an outline is another leader's tip passing by, not a tail. Tips are
        the free ends of the whole connected chain (never cut short); ``within caps`` is
        False when it has more than ``max_pieces`` pieces or more than ``max_length`` total
        length. Chains of more than ``LEADER_SEARCH_LIMIT`` pieces are left out.
        """

        if not self.pieces:
            return []
        starts = []
        for position in self.index.query(box, reach):
            ends = list(zip(self.ends[position], self.pieces[position][:2]))
            near = [box_gap(box, (*point, *point)) <= reach for _, point in ends]
            if all(near):
                starts.append(position)
                continue
            for (node, point), close in zip(ends, near):
                if close and len(self.by_node.get(node, ())) == 1 and not inside(point):
                    starts.append(position)
                    break
        tips: list[tuple[Point, tuple[str, ...], bool]] = []
        seen: set[int] = set()
        for start in starts:
            if start in seen:
                continue
            chain = self._component(start)
            if chain is None:
                continue
            seen.update(chain)
            within = len(chain) <= max_pieces and sum(self.pieces[i][3] for i in chain) <= max_length
            handles = tuple(sorted({self.pieces[i][2] for i in chain}, key=_hex))
            for i in chain:
                for node, point in zip(self.ends[i], self.pieces[i][:2]):
                    if box_gap(box, (*point, *point)) <= reach:
                        continue
                    if sum(1 for j in self.by_node.get(node, ()) if j in chain) == 1:
                        tips.append((point, handles, within))
        return tips

    def _component(self, start: int) -> set[int] | None:
        found = {start}
        frontier = [start]
        while frontier:
            current = frontier.pop()
            for node in self.ends[current]:
                for other in self.by_node.get(node, ()):
                    if other not in found:
                        found.add(other)
                        if len(found) > LEADER_SEARCH_LIMIT:
                            return None
                        frontier.append(other)
        return found


# =========================================================================== end of stand-ins

# --------------------------------------------------------------------------- annotation grammar

MIN_SECTION_TEXT_MM = 100.0
MIN_CIRCLE_SECTION_TEXT_MM = 250.0     # Φ100 / Φ200 are pipes, holes or bars, not column sections
MAX_SECTION_TEXT_MM = 5000.0
MAX_BAR_COUNT = 200
BAR_DIAMETERS_MM = frozenset({6, 8, 10, 12, 14, 16, 18, 20, 22, 25, 28, 32, 36, 40, 50})
STIRRUP_SPACING_MM = (50, 400)

SECTION_RE = re.compile(r"^(?P<b>\d{2,4})x(?P<h>\d{2,4})$")
CIRCLE_SECTION_RE = re.compile(r"^(?:[Dd]=?|[" + GRADE_SYMBOLS + r"])(?P<d>\d{3,4})$")
BAR_PART_RE = re.compile(r"(?P<count>\d{1,3})(?P<grade>" + GRADE_PATTERN + r")(?P<dia>\d{1,2})")
BARS_RE = re.compile(
    r"^\d{1,3}(?:" + GRADE_PATTERN + r")\d{1,2}(?:\+\d{1,3}(?:" + GRADE_PATTERN + r")\d{1,2})*$"
)
STIRRUP_RE = re.compile(
    r"^(?P<grade>" + GRADE_PATTERN + r")(?P<dia>\d{1,2})@(?P<s1>\d{2,3})(?:/(?P<s2>\d{2,3}))?"
    r"(?:[(（](?P<legs>\d+(?:x\d+)?)[)）])?$"
)
_SPACES_RE = re.compile(r"\s+")


def _compact(value: str | None) -> str:
    return _SPACES_RE.sub("", value or "")


def _grade(token: str) -> tuple[str, int | None]:
    found, code, _ = grade_token(token)
    return found, code


@dataclass(frozen=True, slots=True)
class SectionSpec:
    """A section text: ``b×h`` (``shape`` ``rect``) or ``D=600`` / ``Φ600`` (``circle``, ``diameter_mm``).

    ``state``: ``found``, ``unparsed`` (``issues`` says why when the shape fits but a value
    does not: sides 100–5000 mm, diameters 250–5000 mm), ``missing`` or ``ambiguous``
    (``candidates`` lists handles).
    """

    state: str
    raw: str | None = None
    value: str | None = None
    handle: str | None = None
    b_mm: float | None = None
    h_mm: float | None = None
    candidates: tuple[str, ...] = ()
    shape: str | None = None
    diameter_mm: float | None = None
    issues: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "state": self.state, "raw": self.raw, "value": self.value, "handle": self.handle,
            "b_mm": self.b_mm, "h_mm": self.h_mm, "candidates": list(self.candidates),
            "shape": self.shape, "diameter_mm": self.diameter_mm, "issues": list(self.issues),
        }


@dataclass(frozen=True, slots=True)
class BarPart:
    count: int
    grade_token: str
    grade_code: int | None
    diameter_mm: int


@dataclass(frozen=True, slots=True)
class RebarSpec:
    """Bars such as ``16%%13925`` (16 bars, grade glyph ``%%139``, 25 mm).

    The grade stays the CAD glyph token (``grade_code`` 139 for ``%%139``, None for a
    literal ``Φ``/``φ`` or an ASCII ``A``–``D``); it is never translated to a steel grade.
    ``raw`` is verbatim. ``position`` is set for side bars only: ``b_side`` (text above or
    below the section) or ``h_side`` (left or right). A composite text (``4%%13225+8%%13222``)
    keeps every part in ``parts`` and leaves ``diameter_mm`` None. ``state`` ``unparsed``
    with ``issues`` when the text has the shape of bars but a value is implausible
    (unknown glyph code, count outside 1–200, non-standard diameter).
    """

    state: str
    raw: str | None = None
    value: str | None = None
    handle: str | None = None
    count: int | None = None
    grade_token: str | None = None
    grade_code: int | None = None
    diameter_mm: int | None = None
    parts: tuple[BarPart, ...] = ()
    position: str | None = None
    candidates: tuple[str, ...] = ()
    issues: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "state": self.state, "raw": self.raw, "value": self.value, "handle": self.handle,
            "count": self.count, "grade_token": self.grade_token, "grade_code": self.grade_code,
            **grade_fields(self.grade_code),
            "diameter_mm": self.diameter_mm,
            "parts": [
                {"count": p.count, "grade_token": p.grade_token, "grade_code": p.grade_code, **grade_fields(p.grade_code),
                 "diameter_mm": p.diameter_mm}
                for p in self.parts
            ],
            "position": self.position, "candidates": list(self.candidates), "issues": list(self.issues),
        }


@dataclass(frozen=True, slots=True)
class StirrupSpec:
    """Stirrups such as ``φ10@100/200``: dense spacing 100, other spacing 200.

    A single spacing (``φ10@100``) fills ``spacing_mm`` and leaves ``spacing_dense_mm`` None.
    ``legs`` as written: ``4x4`` or ``4``. ``unparsed`` with ``issues`` when a value is
    implausible (spacing outside 50–400, dense spacing above the other, non-standard
    diameter, unknown glyph code). These are column-stirrup limits: on a slab or wall
    drawing they reject valid texts (04/33 ``82C27`` 4 mm, 07/33 ``8096A``/``8096F`` at
    600), so a shared grammar should take its limits from the reader that uses it.
    """

    state: str
    raw: str | None = None
    value: str | None = None
    handle: str | None = None
    grade_token: str | None = None
    grade_code: int | None = None
    diameter_mm: int | None = None
    spacing_dense_mm: int | None = None
    spacing_mm: int | None = None
    legs: str | None = None
    candidates: tuple[str, ...] = ()
    issues: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "state": self.state, "raw": self.raw, "value": self.value, "handle": self.handle,
            "grade_token": self.grade_token, "grade_code": self.grade_code, **grade_fields(self.grade_code),
            "diameter_mm": self.diameter_mm,
            "spacing_dense_mm": self.spacing_dense_mm, "spacing_mm": self.spacing_mm, "legs": self.legs,
            "candidates": list(self.candidates), "issues": list(self.issues),
        }


def annotation_kind(value: str) -> str | None:
    """``section``, ``longitudinal`` or ``stirrup`` for a normalised annotation text, else None.

    By shape only, spaces ignored; the ``parse_*`` functions then check the values.
    """

    text = _compact(value)
    if SECTION_RE.match(text) or CIRCLE_SECTION_RE.match(text):
        return "section"
    if STIRRUP_RE.match(text):
        return "stirrup"
    if BARS_RE.match(text):
        return "longitudinal"
    return None


def parse_section(raw: str, value: str, handle: str | None) -> SectionSpec:
    text = _compact(value)
    match = SECTION_RE.match(text)
    if match is not None:
        b, h = float(match.group("b")), float(match.group("h"))
        if min(b, h) < MIN_SECTION_TEXT_MM or max(b, h) > MAX_SECTION_TEXT_MM:
            return SectionSpec(state="unparsed", raw=raw, value=value, handle=handle,
                               issues=("section_size_out_of_range",))
        return SectionSpec(state="found", raw=raw, value=value, handle=handle, b_mm=b, h_mm=h, shape="rect")
    match = CIRCLE_SECTION_RE.match(text)
    if match is not None:
        diameter = float(match.group("d"))
        if not MIN_CIRCLE_SECTION_TEXT_MM <= diameter <= MAX_SECTION_TEXT_MM:
            return SectionSpec(state="unparsed", raw=raw, value=value, handle=handle,
                               issues=("section_size_out_of_range",))
        return SectionSpec(state="found", raw=raw, value=value, handle=handle, shape="circle", diameter_mm=diameter)
    return SectionSpec(state="unparsed", raw=raw, value=value, handle=handle)


def parse_bars(raw: str, value: str, handle: str | None, *, position: str | None = None) -> RebarSpec:
    text = _compact(value)
    if not BARS_RE.match(text):
        return RebarSpec(state="unparsed", raw=raw, value=value, handle=handle, position=position)
    parts: list[BarPart] = []
    issues: list[str] = []
    for match in BAR_PART_RE.finditer(text):
        token, code, issue = grade_token(match.group("grade"))
        count, diameter = int(match.group("count")), int(match.group("dia"))
        if issue:
            issues.append(issue)
        if not 1 <= count <= MAX_BAR_COUNT:
            issues.append(f"bar_count_out_of_range:{count}")
        if diameter not in BAR_DIAMETERS_MM:
            issues.append(f"bar_diameter_not_standard:{diameter}")
        parts.append(BarPart(count, token, code, diameter))
    if issues:
        return RebarSpec(state="unparsed", raw=raw, value=value, handle=handle, position=position,
                         issues=tuple(dict.fromkeys(issues)))
    first = parts[0]
    single = len(parts) == 1
    return RebarSpec(
        state="found", raw=raw, value=value, handle=handle,
        count=sum(part.count for part in parts),
        grade_token=first.grade_token if all(p.grade_token == first.grade_token for p in parts) else None,
        grade_code=first.grade_code if all(p.grade_code == first.grade_code for p in parts) else None,
        diameter_mm=first.diameter_mm if single else None,
        parts=tuple(parts), position=position,
    )


def parse_stirrup(raw: str, value: str, handle: str | None) -> StirrupSpec:
    match = STIRRUP_RE.match(_compact(value))
    if match is None:
        return StirrupSpec(state="unparsed", raw=raw, value=value, handle=handle)
    token, code, issue = grade_token(match.group("grade"))
    diameter = int(match.group("dia"))
    first, second = int(match.group("s1")), match.group("s2")
    spacings = (first, int(second)) if second else (first,)
    issues = [issue] if issue else []
    if diameter not in BAR_DIAMETERS_MM:
        issues.append(f"bar_diameter_not_standard:{diameter}")
    if any(not STIRRUP_SPACING_MM[0] <= spacing <= STIRRUP_SPACING_MM[1] for spacing in spacings):
        issues.append("stirrup_spacing_out_of_range")
    if second and first > int(second):
        issues.append("stirrup_dense_spacing_above_other")
    if issues:
        return StirrupSpec(state="unparsed", raw=raw, value=value, handle=handle, issues=tuple(issues))
    return StirrupSpec(
        state="found", raw=raw, value=value, handle=handle, grade_token=token, grade_code=code,
        diameter_mm=diameter,
        spacing_dense_mm=first if second else None,
        spacing_mm=int(second) if second else first,
        legs=match.group("legs"),
    )


# --------------------------------------------------------------------------- records


@dataclass(frozen=True, slots=True)
class Outline:
    """A closed outline in DWG world coordinates.

    ``source``: ``closed_polyline``, ``line_loop`` or ``circle``. ``handles`` are every
    entity forming it (ascending for LINE loops); ``anchor`` is the handle that keys it
    (the polyline, or the smallest LINE handle). ``kind`` is ``rect`` when the polygon
    area equals its box area, else ``polygon``; ``circle`` for circles.
    """

    kind: str
    source: str
    handles: tuple[str, ...]
    anchor: str
    layer: str
    role: str | None
    bbox: Box
    points: tuple[Point, ...] = ()
    radius: float | None = None

    @property
    def width(self) -> float:
        return self.bbox[2] - self.bbox[0]

    @property
    def height(self) -> float:
        return self.bbox[3] - self.bbox[1]

    @property
    def center(self) -> Point:
        return box_center(self.bbox)

    def contains(self, point: Point, tol: float = 0.0) -> bool:
        """Inside or on the boundary (within ``tol``)."""

        x, y = point
        if self.kind == "circle" and self.radius is not None:
            cx, cy = self.center
            return math.hypot(x - cx, y - cy) <= self.radius + tol
        b = self.bbox
        if not (b[0] - tol <= x <= b[2] + tol and b[1] - tol <= y <= b[3] + tol):
            return False
        if self.kind == "rect" or len(self.points) < 3:
            return True
        return _point_in_polygon(point, self.points) or _distance_to_polygon(point, self.points) <= tol

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind, "source": self.source, "handles": list(self.handles), "anchor": self.anchor,
            "layer": self.layer, "bbox": list(self.bbox),
            "points": [list(point) for point in self.points], "radius": self.radius,
        }


@dataclass(frozen=True, slots=True)
class MarkLabel:
    """A column mark text, plus the in-place annotation lines stacked under it (if any)."""

    raw: str
    value: str
    key: str
    family: str
    handle: str
    layer: str
    box: Box
    height: float
    block_box: Box
    block_handles: tuple[str, ...]
    section: SectionSpec | None = None
    longitudinal: RebarSpec | None = None
    stirrup: StirrupSpec | None = None


@dataclass(frozen=True, slots=True)
class MarkCandidate:
    raw: str
    key: str
    handle: str
    gap: float
    via: str


@dataclass(frozen=True, slots=True)
class MarkBinding:
    """How an outline got its mark.

    ``state``: ``bound_leader``, ``bound_adjacent``, ``ambiguous`` (``candidates`` lists the
    competing labels, nothing is chosen) or ``unlabeled``. ``gap`` and ``runner_up_gap``
    are in drawing units (adjacency only). ``handles`` = text handles + leader handles.
    """

    state: str
    raw: str | None = None
    key: str | None = None
    family: str | None = None
    text_handles: tuple[str, ...] = ()
    leader_handles: tuple[str, ...] = ()
    gap: float | None = None
    runner_up_gap: float | None = None
    candidates: tuple[MarkCandidate, ...] = ()
    reasons: tuple[str, ...] = ()

    @property
    def bound(self) -> bool:
        return self.state in BOUND_STATES

    @property
    def handles(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys((*self.text_handles, *self.leader_handles)))

    def as_dict(self) -> dict[str, Any]:
        return {
            "value": self.raw, "mark_key": self.key, "family": self.family, "state": self.state,
            "handles": list(self.handles), "leader_handles": list(self.leader_handles),
            "gap_units": self.gap, "runner_up_gap_units": self.runner_up_gap,
            "candidates": [
                {"value": c.raw, "mark_key": c.key, "handle": c.handle, "gap_units": c.gap, "via": c.via}
                for c in self.candidates
            ],
            "reasons": list(self.reasons), "provenance": "deterministic",
        }


@dataclass(frozen=True, slots=True)
class SectionSize:
    """Outline size in millimetres.

    ``status``: ``measured`` (outline × proven unit factor), ``unit_unresolved`` (no mm),
    ``detail_scale_outline`` (an enlarged in-place section drawing, module docstring
    step 4: ``b_mm`` / ``h_mm`` / ``diameter_mm`` are its annotation's, the outline repeating
    them at ``detail_ratio`` mm per unit, the detail scale ``detail_scale``; never compared
    with a schedule as a measurement) or ``size_out_of_range``
    (an outline above the size range kept for its label, which then did not bind it as
    an enlarged drawing; module docstring step 1). Circles fill ``diameter_mm``.
    """

    status: str
    width_units: float
    height_units: float
    b_mm: float | None = None
    h_mm: float | None = None
    diameter_mm: float | None = None
    mm_per_unit: float | None = None
    basis: tuple[str, ...] = ()
    handles: tuple[str, ...] = ()
    reasons: tuple[str, ...] = ()
    detail_ratio: float | None = None
    detail_scale: int | None = None

    @property
    def measured(self) -> bool:
        return self.status == "measured"

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status, "b": self.b_mm, "h": self.h_mm, "diameter": self.diameter_mm,
            "width_units": self.width_units, "height_units": self.height_units,
            "mm_per_unit": self.mm_per_unit, "basis": list(self.basis), "handles": list(self.handles),
            "reasons": list(self.reasons), "detail_ratio": self.detail_ratio, "detail_scale": self.detail_scale,
        }


@dataclass(frozen=True, slots=True)
class AxisRef:
    label: str | None
    orientation: str
    coord: float
    line_handles: tuple[str, ...]
    label_handles: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class GridPosition:
    """Position against the view's own axes.

    ``status``: ``located`` (a labelled axis of each orientation within reach),
    ``partial`` (only one orientation), ``off_grid`` (labelled axes exist but none is
    within reach), ``axes_unlabeled`` (axis lines without labels; no axis is chosen) or
    ``no_axes``. Reach is the largest labelled bay of that orientation, or
    ``GRID_REACH_PAPER_MM`` with a single labelled axis. ``offset_units`` is the column
    centre minus the axis coordinate, None for an orientation without an axis;
    ``offset_mm`` only with a measurable scale (``reasons`` says why not).
    """

    status: str
    x_axis: AxisRef | None = None
    y_axis: AxisRef | None = None
    offset_units: tuple[float | None, float | None] = (None, None)
    offset_mm: tuple[float | None, float | None] | None = None
    reasons: tuple[str, ...] = ()

    @property
    def label(self) -> str | None:
        if self.x_axis is None or self.y_axis is None or not self.x_axis.label or not self.y_axis.label:
            return None
        return f"{self.x_axis.label}/{self.y_axis.label}"

    @property
    def handles(self) -> tuple[str, ...]:
        found: list[str] = []
        for axis in (self.x_axis, self.y_axis):
            if axis is not None:
                found.extend(axis.line_handles[:1] + axis.label_handles[:1])
        return tuple(dict.fromkeys(found))

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "x_axis": self.x_axis.label if self.x_axis else None,
            "y_axis": self.y_axis.label if self.y_axis else None,
            "offset_mm": list(self.offset_mm) if self.offset_mm is not None else None,
            "offset_units": list(self.offset_units),
            "handles": list(self.handles), "reasons": list(self.reasons),
        }


@dataclass(frozen=True, slots=True)
class ColumnNote:
    """A ``此柱…`` note quoted verbatim; ``targets`` is how many columns it reaches."""

    raw: str
    text: str
    handles: tuple[str, ...]
    leader_handles: tuple[str, ...]
    basis: str
    targets: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "raw": self.raw, "text": self.text, "handles": list(self.handles),
            "leader_handles": list(self.leader_handles), "basis": self.basis, "targets": self.targets,
        }


@dataclass(frozen=True, slots=True)
class InlineAnnotation:
    """In-place section annotation bound to an outline with its mark (截面注写)."""

    section: SectionSpec
    longitudinal: RebarSpec
    stirrup: StirrupSpec
    side_bars: tuple[RebarSpec, ...]
    handles: tuple[str, ...]
    block_box: Box

    def as_dict(self) -> dict[str, Any]:
        return {
            "section": self.section.as_dict(), "longitudinal": self.longitudinal.as_dict(),
            "stirrup": self.stirrup.as_dict(), "side_bars": [bar.as_dict() for bar in self.side_bars],
            "handles": list(self.handles), "block_box": list(self.block_box),
        }


@dataclass(frozen=True, slots=True)
class ColumnInstance:
    """One column outline on one column-plan view, with everything read about it."""

    drawing_id: str
    formal_number: str
    drawing_title: str
    view_key: str
    view_title: str | None
    view_title_handles: tuple[str, ...]
    outline: Outline
    mark: MarkBinding
    section: SectionSize
    unit: UnitFactor
    grid: GridPosition
    elevation_range: LevelRange | None
    inline: InlineAnnotation | None = None
    notes: tuple[ColumnNote, ...] = ()
    flags: tuple[str, ...] = ()
    placement: Point | None = None

    @property
    def center(self) -> Point:
        """The column's centre: the outline's, or where an enlarged in-place drawing places it."""

        return self.placement if self.placement is not None else self.outline.center

    @property
    def anchor(self) -> str:
        return self.outline.anchor

    @property
    def handles(self) -> tuple[str, ...]:
        found = [*self.outline.handles, *self.mark.handles]
        if self.inline is not None:
            found.extend(self.inline.handles)
        for note in self.notes:
            found.extend((*note.handles, *note.leader_handles))
        return tuple(dict.fromkeys(found))

    @property
    def source(self) -> dict[str, Any]:
        return {
            "drawing_number": self.drawing_id, "formal_number": self.formal_number,
            "drawing_title": self.drawing_title, "handle": self.outline.anchor, "bbox": list(self.outline.bbox),
        }

    def as_dict(self) -> dict[str, Any]:
        """JSON-ready reader record (WP-D builds the ``column_instance`` fact value from it)."""

        level = self.elevation_range
        return {
            "drawing_id": self.drawing_id, "formal_number": self.formal_number, "view_key": self.view_key,
            "view_title": self.view_title,
            "mark": self.mark.as_dict(),
            "outline": self.outline.as_dict(),
            "center": list(self.center),
            "section_mm": self.section.as_dict(),
            "unit_factor": self.unit.as_fact(),
            "grid": self.grid.as_dict(),
            "elevation_range": level_range_dict(level, self.view_title_handles),
            "inline_annotation": self.inline.as_dict() if self.inline else None,
            "notes": [note.as_dict() for note in self.notes],
            "flags": list(self.flags),
            "handles": list(self.handles),
            "source": self.source,
        }


@dataclass(frozen=True, slots=True)
class StrayMark:
    label: MarkLabel
    reason: str


@dataclass(frozen=True, slots=True)
class ColumnPlanReading:
    """Result of :func:`read_column_plan` for one view.

    ``status``: ``read``; ``not_a_column_plan`` (view type is slab/beam/foundation/schedule…)
    or ``no_column_marks`` (no column-family mark in the view, e.g. 07/33's YBZ plan):
    both yield no instances and list the outlines as ``base_outlines``. ``reasons`` says
    why a view gave no instances (``view_type:<type>``, ``no_column_family_marks``,
    ``only_wall_column_marks``, ``no_outlines_on_column_layers``,
    ``outlines_on_unmapped_layers:<layers>`` for closed outlines beside the marks on
    layers without a column role, e.g. a non-PKPM layer naming).
    """

    drawing_id: str
    formal_number: str
    view_key: str
    view_type: str | None
    view_title: str | None
    status: str
    unit: UnitFactor
    instances: tuple[ColumnInstance, ...] = ()
    base_outlines: tuple[Outline, ...] = ()
    rejected_outlines: tuple[tuple[Outline, str], ...] = ()
    stray_marks: tuple[StrayMark, ...] = ()
    wall_column_marks: tuple[str, ...] = ()
    unbound_notes: tuple[ColumnNote, ...] = ()
    open_line_groups: tuple[tuple[str, ...], ...] = ()
    skipped_outline_entities: tuple[tuple[str, str], ...] = ()
    reasons: tuple[str, ...] = ()

    @property
    def counts(self) -> dict[str, int]:
        states = [instance.mark.state for instance in self.instances]
        return {
            "outlines": len(self.instances),
            "bound": sum(state in BOUND_STATES for state in states),
            "bound_leader": states.count(STATE_BOUND_LEADER),
            "bound_adjacent": states.count(STATE_BOUND_ADJACENT),
            "ambiguous": states.count(STATE_AMBIGUOUS),
            "unlabeled": states.count(STATE_UNLABELED),
            "line_loop_outlines": sum(i.outline.source == "line_loop" for i in self.instances),
            "section_measured": sum(i.section.measured for i in self.instances),
            "detail_scale_outlines": sum(i.section.status == "detail_scale_outline" for i in self.instances),
            "grid_located": sum(i.grid.status == "located" for i in self.instances),
            "base_outlines": len(self.base_outlines),
            "rejected_outlines": len(self.rejected_outlines),
            "stray_marks": len(self.stray_marks),
            "wall_column_marks": len(self.wall_column_marks),
            "notes_bound": len({note.handles for i in self.instances for note in i.notes}),
            "notes_unbound": len(self.unbound_notes),
        }


def level_range_dict(level: LevelRange | None, fallback_handles: Sequence[str] = ()) -> dict[str, Any] | None:
    """JSON form of a level range: ``{raw, handles, lower: {name, value_m, raw}, upper: …}``."""

    if level is None:
        return None
    return {
        "raw": level.raw, "kind": level.kind, "separator": level.separator, "scope": level.scope,
        "handles": list(level.handles or fallback_handles),
        "lower": {"name": level.lower.name, "value_m": level.lower.value_m, "raw": level.lower.raw},
        "upper": {"name": level.upper.name, "value_m": level.upper.value_m, "raw": level.upper.raw},
    }


# --------------------------------------------------------------------------- geometry helpers


def _hex(handle: str) -> int:
    try:
        return int(handle, 16)
    except ValueError:
        return 0


def _area(points: Sequence[Point]) -> float:
    total = 0.0
    for (x0, y0), (x1, y1) in zip(points, [*points[1:], points[0]]):
        total += x0 * y1 - x1 * y0
    return abs(total) / 2.0


def _point_in_polygon(point: Point, polygon: Sequence[Point]) -> bool:
    x, y = point
    inside = False
    for (x0, y0), (x1, y1) in zip(polygon, [*polygon[1:], polygon[0]]):
        if (y0 > y) != (y1 > y):
            cross = x0 + (y - y0) * (x1 - x0) / (y1 - y0)
            if x < cross:
                inside = not inside
    return inside


def _segment_distance(point: Point, a: Point, b: Point) -> float:
    (px, py), (ax, ay), (bx, by) = point, a, b
    dx, dy = bx - ax, by - ay
    length = dx * dx + dy * dy
    t = 0.0 if length <= 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / length))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _distance_to_polygon(point: Point, polygon: Sequence[Point]) -> float:
    return min(_segment_distance(point, a, b) for a, b in zip(polygon, [*polygon[1:], polygon[0]]))


def _simplify(points: Sequence[Point], tol: float) -> tuple[Point, ...]:
    """Drop repeated and collinear vertices of a closed ring."""

    ring: list[Point] = []
    for point in points:
        if not ring or math.hypot(point[0] - ring[-1][0], point[1] - ring[-1][1]) > tol:
            ring.append(point)
    if len(ring) > 1 and math.hypot(ring[0][0] - ring[-1][0], ring[0][1] - ring[-1][1]) <= tol:
        ring.pop()
    changed = True
    while changed and len(ring) > 3:
        changed = False
        for index in range(len(ring)):
            a, b, c = ring[index - 1], ring[index], ring[(index + 1) % len(ring)]
            cross = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
            span = math.hypot(c[0] - a[0], c[1] - a[1])
            if span > 0 and abs(cross) / span <= tol:
                ring.pop(index)
                changed = True
                break
    return tuple(ring)


def _polygon_outline(points: Sequence[Point], *, source: str, handles: Sequence[str], layer: str,
                     role: str | None, tol: float) -> Outline | None:
    ring = _simplify(points, tol)
    if len(ring) < 3:
        return None
    xs, ys = [p[0] for p in ring], [p[1] for p in ring]
    bbox = (min(xs), min(ys), max(xs), max(ys))
    width, height = bbox[2] - bbox[0], bbox[3] - bbox[1]
    if width <= tol or height <= tol:
        return None
    is_rect = abs(_area(ring) - width * height) <= 1e-3 * width * height
    ordered = tuple(sorted(dict.fromkeys(handles), key=_hex))
    return Outline(
        kind="rect" if is_rect else "polygon", source=source, handles=ordered,
        anchor=ordered[0], layer=layer, role=role, bbox=bbox, points=ring,
    )


class _Snap:
    """Union of points within ``tol`` (grid hashing with neighbour lookup)."""

    def __init__(self, tol: float) -> None:
        self.tol = max(tol, 1e-9)
        self.cells: dict[tuple[int, int], list[int]] = {}
        self.points: list[Point] = []

    def node(self, point: Point) -> int:
        cx, cy = math.floor(point[0] / self.tol), math.floor(point[1] / self.tol)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for index in self.cells.get((cx + dx, cy + dy), ()):
                    other = self.points[index]
                    if math.hypot(other[0] - point[0], other[1] - point[1]) <= self.tol:
                        return index
        self.points.append(point)
        self.cells.setdefault((cx, cy), []).append(len(self.points) - 1)
        return len(self.points) - 1


def find_outlines(
    entities: Iterable[Entity],
    *,
    roles: frozenset[str] = COLUMN_ROLES,
    tolerance: float = LOOP_TOLERANCE,
) -> tuple[list[Outline], list[tuple[str, ...]], list[tuple[str, str]]]:
    """Closed outlines on ``roles`` layers: ``(outlines, open LINE groups, skipped (handle, reason))``.

    ``tolerance`` is in drawing units (callers scale it by ``Sheet.paper_scale``).
    Nested block rows are skipped (their handles are not unique per insert).
    """

    outlines: list[Outline] = []
    skipped: list[tuple[str, str]] = []
    loose: list[tuple[Point, Point, Entity]] = []
    for entity in entities:
        if entity.role not in roles:
            continue
        if entity.nested:
            skipped.append((entity.owner_handle, "nested_block_entity"))
            continue
        if entity.kind == "circle" and entity.points and entity.radius:
            (cx, cy), radius = entity.points[0], float(entity.radius)
            outlines.append(Outline(
                kind="circle", source="circle", handles=(entity.handle,), anchor=entity.handle,
                layer=entity.layer, role=entity.role, bbox=(cx - radius, cy - radius, cx + radius, cy + radius),
                points=(entity.points[0],), radius=radius,
            ))
            continue
        if entity.kind == "segment" and len(entity.points) == 2:
            loose.append((entity.points[0], entity.points[1], entity))
            continue
        if entity.kind != "polyline" or len(entity.points) < 2:
            continue
        points = list(entity.points)
        ring_closed = entity.closed or (len(points) > 2 and math.hypot(
            points[0][0] - points[-1][0], points[0][1] - points[-1][1]) <= tolerance)
        if not ring_closed:
            for start, end in entity.segments(include_bulged=True):
                loose.append((start, end, entity))
            continue
        if any(abs(bulge) > 1e-9 for bulge in entity.bulges):
            skipped.append((entity.handle, "arc_outline_not_read"))
            continue
        outline = _polygon_outline(points, source="closed_polyline", handles=(entity.handle,),
                                   layer=entity.layer, role=entity.role, tol=tolerance)
        if outline is None:
            skipped.append((entity.handle, "degenerate_outline"))
        else:
            outlines.append(outline)
    loops, open_groups = _line_loops(loose, tolerance)
    outlines.extend(loops)
    outlines.sort(key=lambda item: _hex(item.anchor))
    return outlines, open_groups, skipped


def _line_loops(
    pieces: Sequence[tuple[Point, Point, Entity]],
    tol: float,
) -> tuple[list[Outline], list[tuple[str, ...]]]:
    if not pieces:
        return [], []
    snap = _Snap(tol)
    ends = [(snap.node(start), snap.node(end)) for start, end, _ in pieces]
    parent = list(range(len(pieces)))

    def find(item: int) -> int:
        while parent[item] != item:
            parent[item] = parent[parent[item]]
            item = parent[item]
        return item

    by_node: dict[int, list[int]] = {}
    for position, (a, b) in enumerate(ends):
        by_node.setdefault(a, []).append(position)
        by_node.setdefault(b, []).append(position)
    for members in by_node.values():
        for other in members[1:]:
            ra, rb = find(members[0]), find(other)
            if ra != rb:
                parent[rb] = ra
    groups: dict[int, list[int]] = {}
    for position in range(len(pieces)):
        groups.setdefault(find(position), []).append(position)
    loops: list[Outline] = []
    open_groups: list[tuple[str, ...]] = []
    for members in groups.values():
        handles = tuple(sorted({pieces[i][2].handle for i in members}, key=_hex))
        nodes = {node for i in members for node in ends[i]}
        degree_ok = all(sum(node in ends[i] for i in members) == 2 for node in nodes)
        if len(members) < 3 or not degree_ok or len(nodes) != len(members) or any(a == b for a, b in (ends[i] for i in members)):
            open_groups.append(handles)
            continue
        ring = _walk_ring(members, ends, snap.points)
        first = pieces[members[0]][2]
        outline = _polygon_outline(ring, source="line_loop", handles=handles, layer=first.layer,
                                   role=first.role, tol=tol) if ring else None
        if outline is None:
            open_groups.append(handles)
        else:
            loops.append(outline)
    return loops, open_groups


def _walk_ring(members: Sequence[int], ends: Sequence[tuple[int, int]], points: Sequence[Point]) -> list[Point]:
    remaining = set(members)
    current = members[0]
    remaining.discard(current)
    start, node = ends[current]
    ring = [points[start]]
    while node != start:
        ring.append(points[node])
        step = next((i for i in remaining if node in ends[i]), None)
        if step is None:
            return []
        remaining.discard(step)
        a, b = ends[step]
        node = b if a == node else a
    return ring if not remaining else []


# --------------------------------------------------------------------------- labels


def top_level_texts(view: SubView) -> list[Entity]:
    """Text entities of a view, block internals excluded."""

    return [entity for entity in view.entities if entity.text is not None and not entity.nested]


def annotation_stack(mark: Entity, texts_index: GridIndex, texts: Sequence[Entity]) -> list[tuple[str, Entity]]:
    """Left-aligned annotation lines directly under a mark, top down: ``[(kind, entity)]``.

    ``kind`` is ``section``, ``longitudinal`` or ``stirrup`` (each at most once); the
    stack stops at the first line that is none of these. ``texts_index`` indexes the
    text boxes of ``texts``.
    """

    info = mark.text
    height = info.height
    found: list[tuple[str, Entity]] = []
    current = mark
    for _ in range(3):
        cur = current.text
        probe = (cur.box[0] - 0.5 * height, cur.box[1] - STACK_PITCH * height, cur.box[0] + 0.5 * height, cur.box[1])
        best: tuple[float, Entity] | None = None
        for position in texts_index.query(probe):
            other = texts[position]
            if other.handle == current.handle or other.handle == mark.handle:
                continue
            o = other.text
            if abs(o.height - height) > 0.1 * height or abs(o.box[0] - info.box[0]) > 0.3 * height:
                continue
            drop = cur.box[1] - o.box[3]
            if drop < -0.3 * height or drop > (STACK_PITCH - 1.0) * height:
                continue
            if best is None or drop < best[0]:
                best = (drop, other)
        if best is None:
            break
        kind = annotation_kind(best[1].text.value)
        if kind is None or any(kind == seen for seen, _ in found):
            break
        found.append((kind, best[1]))
        current = best[1]
    return found


def _labels(view: SubView) -> tuple[list[MarkLabel], list[str]]:
    texts = top_level_texts(view)
    index = GridIndex([entity.text.box for entity in texts] or [(0.0, 0.0, 0.0, 0.0)])
    labels: list[MarkLabel] = []
    wall: list[str] = []
    for entity in texts:
        info = entity.text
        mark = parse_mark(info.value)
        if mark is None:
            continue
        if mark.category == "wall_column":
            wall.append(entity.handle)
            continue
        if mark.category != "column":
            continue
        stack = annotation_stack(entity, index, texts)
        block = box_union([info.box, *(item.text.box for _, item in stack)]) or info.box
        parsed: dict[str, Any] = {}
        for kind, item in stack:
            (raw, value), handle = item.text.spec, item.handle
            if kind == "section":
                parsed["section"] = parse_section(raw, value, handle)
            elif kind == "longitudinal":
                parsed["longitudinal"] = parse_bars(raw, value, handle)
            else:
                parsed["stirrup"] = parse_stirrup(raw, value, handle)
        labels.append(MarkLabel(
            raw=info.raw.strip(), value=info.value, key=mark.key, family=mark.family, handle=entity.handle,
            layer=entity.layer, box=info.box, height=info.height, block_box=block,
            block_handles=(entity.handle, *(item.handle for _, item in stack)),
            section=parsed.get("section"), longitudinal=parsed.get("longitudinal"), stirrup=parsed.get("stirrup"),
        ))
    return labels, wall


def _hits(outlines: Sequence[Outline], index: GridIndex, point: Point, tol: float) -> list[int]:
    return [i for i in index.query((*point, *point), tol) if outlines[i].contains(point, tol)]


# --------------------------------------------------------------------------- binding

LeaderTips = Callable[[MarkLabel, Callable[[Point], bool]], list[tuple[Point, tuple[str, ...], bool]]]


def _bind(
    outlines: Sequence[Outline],
    labels: Sequence[MarkLabel],
    leader_tips: LeaderTips,
    *,
    reach: float,
    point_tol: float,
) -> tuple[list[MarkBinding], list[StrayMark], dict[int, int]]:
    """Binding per outline, stray labels, and ``outline position → label position`` when bound."""

    if not outlines:
        return [], [StrayMark(label, "no_outline_within_reach") for label in labels], {}
    index = GridIndex([outline.bbox for outline in outlines])

    def inside(point: Point) -> bool:
        return bool(_hits(outlines, index, point, point_tol))

    def candidate(i: int, gap: float, via: str) -> MarkCandidate:
        return MarkCandidate(labels[i].raw, labels[i].key, labels[i].handle, gap, via)

    hits: dict[int, dict[int, tuple[str, ...]]] = {}
    within_caps: set[tuple[int, int]] = set()
    for i, label in enumerate(labels):
        for tip, chain, within in leader_tips(label, inside):
            for j in _hits(outlines, index, tip, point_tol):
                if within and (i, j) not in within_caps:
                    within_caps.add((i, j))
                    hits.setdefault(i, {})[j] = chain
                else:
                    hits.setdefault(i, {}).setdefault(j, chain)
    label_gaps = {
        i: sorted((box_gap(label.box, outlines[j].bbox), j) for j in index.query(label.box, 8.0 * reach + label.height * 4))
        for i, label in enumerate(labels)
    }
    label_index = GridIndex([label.box for label in labels] or [(0.0, 0.0, 0.0, 0.0)])
    label_pad = 8.0 * reach + max((label.height for label in labels), default=0.0) * 4

    def outline_gaps(j: int) -> list[tuple[float, int]]:
        if not labels:
            return []
        return sorted((box_gap(labels[i].box, outlines[j].bbox), i) for i in label_index.query(outlines[j].bbox, label_pad))

    claims: dict[int, list[MarkCandidate]] = {}
    claim_chains: dict[int, list[str]] = {}
    via_leader: dict[int, list[tuple[int, tuple[str, ...]]]] = {}
    conflicted: set[int] = set()
    for i, targets in sorted(hits.items()):
        beside = [(gap, j) for gap, j in label_gaps[i] if gap <= reach and j not in targets]
        if beside:
            conflicted.add(i)
            for j, chain in targets.items():
                claims.setdefault(j, []).append(candidate(i, 0.0, "leader"))
                claim_chains.setdefault(j, []).extend(chain)
            for gap, j in beside:
                claims.setdefault(j, []).append(candidate(i, gap, "adjacent"))
            continue
        for j, chain in targets.items():
            via_leader.setdefault(j, []).append((i, chain))
    for j, items in via_leader.items():
        keys = {labels[i].key for i, _ in items}
        rivals = [(gap, k) for gap, k in outline_gaps(j) if gap <= reach and k not in hits and labels[k].key not in keys]
        if rivals:
            claims.setdefault(j, []).extend(candidate(i, 0.0, "leader") for i, _ in items)
            claims[j].extend(candidate(k, gap, "adjacent") for gap, k in rivals)
            claim_chains.setdefault(j, []).extend(h for _, chain in items for h in chain)
    bindings: dict[int, MarkBinding] = {}
    label_of: dict[int, int] = {}
    for j, found in claims.items():
        unique = {(item.handle, item.via): item for item in found}
        bindings[j] = MarkBinding(
            state=STATE_AMBIGUOUS, leader_handles=tuple(dict.fromkeys(claim_chains.get(j, ()))),
            candidates=tuple(unique.values()), reasons=("leader_and_adjacency_disagree",),
        )
    for j, items in via_leader.items():
        if j in bindings:
            continue
        keys = {labels[i].key for i, _ in items}
        sure = [(i, handles) for i, handles in items if (i, j) in within_caps]
        if len(keys) == 1 and sure:
            texts = tuple(dict.fromkeys(labels[i].handle for i, _ in sure))
            label = labels[sure[0][0]]
            bindings[j] = MarkBinding(
                state=STATE_BOUND_LEADER, raw=label.raw, key=label.key, family=label.family,
                text_handles=texts, leader_handles=tuple(dict.fromkeys(h for _, handles in sure for h in handles)),
                reasons=("several_labels_same_mark",) if len(texts) > 1 else (),
            )
            label_of[j] = sure[0][0]
        else:
            bindings[j] = MarkBinding(
                state=STATE_AMBIGUOUS, leader_handles=tuple(dict.fromkeys(h for _, handles in items for h in handles)),
                candidates=tuple(candidate(i, 0.0, "leader") for i, _ in items),
                reasons=("leaders_from_different_marks",) if len(keys) > 1 else ("leader_exceeds_caps",),
            )
    free_labels = [i for i in range(len(labels)) if i not in hits]
    free_outlines = [j for j in range(len(outlines)) if j not in bindings]
    free_set = set(free_outlines)
    consumed: set[int] = set()
    adjacent: dict[int, tuple[int, float, float]] = {}
    for i in free_labels:
        gaps = label_gaps[i]
        if not gaps:
            continue
        gap, j = gaps[0]
        if gap > reach or j not in free_set or j in adjacent:
            continue
        runner = gaps[1][0] if len(gaps) > 1 else math.inf
        others = outline_gaps(j)
        nearest_gap, nearest = others[0]
        second = others[1][0] if len(others) > 1 else math.inf
        floor = RUNNER_UP_FLOOR * labels[i].height
        if nearest != i:
            continue
        if runner < RUNNER_UP_RATIO * gap or runner - gap < floor:
            continue
        if second < RUNNER_UP_RATIO * nearest_gap or second - nearest_gap < floor:
            continue
        adjacent[j] = (i, gap, min(runner, second))
        consumed.add(i)
    for j, (i, gap, runner) in adjacent.items():
        label = labels[i]
        bindings[j] = MarkBinding(
            state=STATE_BOUND_ADJACENT, raw=label.raw, key=label.key, family=label.family,
            text_handles=(label.handle,), gap=gap, runner_up_gap=None if math.isinf(runner) else runner,
        )
        label_of[j] = i
    open_labels = set(free_labels) - consumed
    for j in free_outlines:
        if j in bindings:
            continue
        near = [(gap, i) for gap, i in outline_gaps(j) if gap <= reach]
        open_near = [(gap, i) for gap, i in near if i in open_labels]
        if open_near:
            bindings[j] = MarkBinding(
                state=STATE_AMBIGUOUS,
                candidates=tuple(candidate(i, gap, "adjacent") for gap, i in open_near),
                reasons=("no_clear_mutual_nearest",),
            )
        else:
            reasons = ("nearest_label_bound_elsewhere",) if near else ()
            bindings[j] = MarkBinding(state=STATE_UNLABELED, reasons=reasons)
    strays: list[StrayMark] = []
    for i in free_labels:
        if i in consumed:
            continue
        gaps = label_gaps[i]
        reason = "contested" if gaps and gaps[0][0] <= reach else "no_outline_within_reach"
        strays.append(StrayMark(labels[i], reason))
    for i in sorted(hits):
        if i in conflicted:
            strays.append(StrayMark(labels[i], "leader_and_adjacency_disagree"))
        elif not any(bindings[j].bound for j in hits[i]):
            capped = not any((i, j) in within_caps for j in hits[i])
            strays.append(StrayMark(labels[i], "leader_exceeds_caps" if capped else "leader_target_contested"))
    return [bindings[j] for j in range(len(outlines))], strays, label_of


def _leads_into(label: MarkLabel, outlines: Sequence[Outline], leader_tips: LeaderTips, point_tol: float,
                caps: bool = True) -> bool:
    index = GridIndex([outline.bbox for outline in outlines])

    def inside(point: Point) -> bool:
        return bool(_hits(outlines, index, point, point_tol))

    return any(inside(tip) for tip, _, within in leader_tips(label, inside) if within or not caps)


def _labelled_as_detail(
    view: SubView,
    outline: Outline,
    labels: Sequence[MarkLabel],
    unit: UnitFactor,
    paper_scale: float,
    reach: float,
    point_tol: float,
    leader_tips: LeaderTips,
) -> bool:
    """Whether a label beside the outline, or leading into it, passes the enlarged-section test with it."""

    for label in labels:
        if label.section is None or label.section.state != "found":
            continue
        if box_gap(label.box, outline.bbox) > reach and not _leads_into(label, [outline], leader_tips, point_tol):
            continue
        content = _detail_content(view, outline, _side_bars(view, outline, label.height), point_tol)
        if _section(outline, unit, label, paper_scale, content)[0].status == "detail_scale_outline":
            return True
    return False


def _stray_beside_sized_out(
    stray: StrayMark,
    sized_out: Sequence[Outline],
    reach: float,
    point_tol: float,
    leader_tips: LeaderTips,
) -> StrayMark:
    if stray.reason != "no_outline_within_reach":
        return stray
    near = any(box_gap(stray.label.box, outline.bbox) <= reach for outline in sized_out)
    if near or _leads_into(stray.label, sized_out, leader_tips, point_tol, caps=False):
        return replace(stray, reason="outline_rejected_for_size")
    return stray


# --------------------------------------------------------------------------- section, grid, notes


def _detail_scale(ratio: float, factor: float, paper_scale: float) -> int | None:
    """The detail scale (denominator) a drawing at ``ratio`` mm per unit is drawn at, if standard."""

    if ratio > ENLARGED_MAX_SHARE * factor:
        return None
    denominator = ratio * paper_scale
    return next((scale for scale in DETAIL_SCALES if abs(denominator - scale) <= DETAIL_SCALE_TOLERANCE * scale), None)


def _detail_content(view: SubView, outline: Outline, side_bars: Sequence[RebarSpec], tol: float) -> tuple[str, ...]:
    """What makes an outline look like a section drawing: bars drawn inside it, side-bar texts beside it."""

    found: list[str] = []
    box = pad_box(outline.bbox, tol)
    if any(entity.role in DETAIL_CONTENT_ROLES and entity.bbox is not None and _inside(entity.bbox, box)
           for entity in view.sheet.query(box) if view.contains(entity)):
        found.append("reinforcement_drawn_inside")
    if side_bars:
        found.append("side_bar_texts_beside")
    return tuple(found)


def _enlarged(width: float, height: float, section: SectionSpec, ratio: float, scale: int,
              swapped: bool, content: Sequence[str]) -> tuple[SectionSize, tuple[str, ...]]:
    """The section an enlarged drawing states: its annotation, whose sides the outline
    repeats at one detail scale (b along the drawing's x unless swapped)."""

    reasons: tuple[str, ...] = (
        "outline_drawn_at_detail_scale", f"detail_scale_1:{scale}", *(f"detail_content:{item}" for item in content),
    )
    flags: tuple[str, ...] = ("enlarged_section_detail",)
    if swapped:
        reasons += ("annotation_b_h_swapped",)
        flags += ("enlarged_section_rotated",)
    if section.shape == "circle":
        sizes: dict[str, float | None] = {"diameter_mm": section.diameter_mm}
    else:
        sizes = {"b_mm": section.h_mm, "h_mm": section.b_mm} if swapped else {"b_mm": section.b_mm, "h_mm": section.h_mm}
    return SectionSize(
        status="detail_scale_outline", width_units=width, height_units=height, **sizes,
        mm_per_unit=None, basis=("inline_section_text_over_outline",),
        handles=(section.handle,) if section.handle else (),
        reasons=reasons, detail_ratio=round(ratio, 6), detail_scale=scale,
    ), flags


def _in_place(view: SubView, outline: Outline, section: SectionSize, unit: UnitFactor) -> tuple[Point | None, tuple[str, ...]]:
    """Where the column of an enlarged in-place drawing stands (截面注写 原位放大).

    The drawing is enlarged about the axes through the column, so the outline centre's
    offset from each of them is drawn at the detail scale: the column centre is that axis
    plus the offset × detail ratio ÷ plan factor. The axis of an orientation is a view axis,
    labelled or not, crossing the outline (the nearest to its centre when several); without
    one of each orientation the column cannot be placed and keeps the drawn centre."""

    if section.status != "detail_scale_outline" or not unit.proven or not section.detail_ratio:
        return None, ()
    shrink = section.detail_ratio / float(unit.mm_per_unit)
    x0, y0, x1, y1 = outline.bbox
    placed: list[float] = []
    for orientation, value, (low, high), (across_low, across_high) in (
        ("vertical", outline.center[0], (x0, x1), (y0, y1)),
        ("horizontal", outline.center[1], (y0, y1), (x0, x1)),
    ):
        crossing = [
            axis.coord for axis in view.axes
            if axis.orientation == orientation and low <= axis.coord <= high
            and min(axis.extent) <= across_high and max(axis.extent) >= across_low
        ]
        if not crossing:
            return None, (f"detail_outline_no_{orientation}_axis_through_it",)
        anchor = min(crossing, key=lambda coord: (abs(value - coord), coord))
        placed.append(anchor + (value - anchor) * shrink)
    return (placed[0], placed[1]), ("detail_outline_placed_about_its_axes",)


def _section(
    outline: Outline,
    unit: UnitFactor,
    label: MarkLabel | None,
    paper_scale: float = 1.0,
    content: Sequence[str] = (),
) -> tuple[SectionSize, tuple[str, ...]]:
    width, height = outline.width, outline.height
    handles = unit.handles
    if not unit.proven:
        return SectionSize(
            status="unit_unresolved", width_units=width, height_units=height,
            reasons=("unit_unresolved", *unit.reasons), handles=handles,
        ), ()
    factor = float(unit.mm_per_unit)
    section = label.section if label is not None and label.section is not None else None
    found = section is not None and section.state == "found"
    tol = SECTION_TOLERANCE_MM
    mismatch = ("inline_section_mismatch",)
    if outline.kind == "circle":
        diameter = round(width * factor, 1)
        measured = SectionSize(
            status="measured", width_units=width, height_units=height, diameter_mm=diameter,
            mm_per_unit=factor, basis=("outline_times_unit_factor",), handles=handles,
        )
        if not found:
            return measured, ()
        if section.shape != "circle":
            return replace(measured, reasons=("inline_section_shape_differs",)), mismatch
        if abs(section.diameter_mm - diameter) <= tol:
            return measured, ()
        scale = _detail_scale(section.diameter_mm / width, factor, paper_scale)
        if scale is not None and content:
            return _enlarged(width, height, section, section.diameter_mm / width, scale, False, content)
        return replace(measured, reasons=("inline_section_text_differs", *_fits_without_content(scale))), mismatch
    b_mm, h_mm = round(width * factor, 1), round(height * factor, 1)
    measured = SectionSize(
        status="measured", width_units=width, height_units=height, b_mm=b_mm, h_mm=h_mm,
        mm_per_unit=factor, basis=("outline_times_unit_factor",), handles=handles,
    )
    if not found:
        return measured, ()
    if section.shape != "rect":
        return replace(measured, reasons=("inline_section_shape_differs",)), mismatch
    if abs(section.b_mm - b_mm) <= tol and abs(section.h_mm - h_mm) <= tol:
        return measured, ()
    if abs(section.b_mm - h_mm) <= tol and abs(section.h_mm - b_mm) <= tol:
        return replace(measured, reasons=("inline_section_turned_90",)), ("inline_section_rotated",)
    fits: int | None = None
    for swapped, (side_b, side_h) in ((False, (width, height)), (True, (height, width))):
        ratio_b, ratio_h = section.b_mm / side_b, section.h_mm / side_h
        if abs(ratio_b - ratio_h) > RATIO_AGREEMENT * ratio_b:
            continue
        scale = _detail_scale(ratio_b, factor, paper_scale)
        if scale is not None and content:
            return _enlarged(width, height, section, ratio_b, scale, swapped, content)
        fits = fits or scale
    return replace(measured, reasons=("inline_section_text_differs", *_fits_without_content(fits))), mismatch


def _fits_without_content(scale: int | None) -> tuple[str, ...]:
    return (f"detail_scale_1:{scale}_fits_without_detail_content",) if scale else ()


def _axis_ref(axis: Axis) -> AxisRef:
    return AxisRef(axis.label, axis.orientation, axis.coord, axis.line_handles, axis.label_handles)


def _axis_reach(labelled: Sequence[Axis], paper_scale: float) -> float:
    coords = sorted(axis.coord for axis in labelled)
    bays = [high - low for low, high in zip(coords, coords[1:])]
    return max(bays) if bays else GRID_REACH_PAPER_MM * paper_scale


def _grid(
    view: SubView,
    center: Point,
    unit: UnitFactor,
    section: SectionSize,
    paper_scale: float = 1.0,
    placement: tuple[str, ...] = (),
) -> GridPosition:
    """``center`` is the column's: an enlarged drawing's placed centre (``placement`` its
    reasons, ``_in_place``), which has offsets in millimetres; unplaced, it has none."""

    if not view.axes:
        return GridPosition(status="no_axes", reasons=("view_has_no_axes",))
    chosen: dict[str, Axis | None] = {}
    reasons: list[str] = list(placement)
    placed = "detail_outline_placed_about_its_axes" in placement
    labelled_any = False
    for orientation, value in (("vertical", center[0]), ("horizontal", center[1])):
        labelled = [
            axis for axis in view.axes
            if axis.orientation == orientation and axis.label and "duplicate_label" not in axis.flags
        ]
        chosen[orientation] = None
        if not labelled:
            reasons.append(f"no_labelled_{orientation}_axis")
            continue
        labelled_any = True
        best = min(labelled, key=lambda axis: (abs(value - axis.coord), axis.coord))
        if abs(value - best.coord) > _axis_reach(labelled, paper_scale):
            reasons.append(f"nearest_{orientation}_axis_out_of_reach")
            continue
        chosen[orientation] = best
    x_axis, y_axis = chosen["vertical"], chosen["horizontal"]
    dx = center[0] - x_axis.coord if x_axis is not None else None
    dy = center[1] - y_axis.coord if y_axis is not None else None
    if not labelled_any:
        status = "axes_unlabeled"
    elif x_axis is not None and y_axis is not None:
        status = "located"
    elif x_axis is None and y_axis is None:
        status = "off_grid"
    else:
        status = "partial"
    offset_mm: tuple[float | None, float | None] | None = None
    if section.status == "detail_scale_outline" and not placed:
        reasons.append("outline_drawn_at_detail_scale")
    elif section.status == "size_out_of_range":
        reasons.append("outline_size_out_of_range")
    elif not unit.proven:
        reasons.append("unit_unresolved")
    elif dx is not None or dy is not None:
        factor = float(unit.mm_per_unit)
        offset_mm = (
            round(dx * factor, 1) if dx is not None else None,
            round(dy * factor, 1) if dy is not None else None,
        )
    return GridPosition(
        status=status,
        x_axis=_axis_ref(x_axis) if x_axis is not None else None,
        y_axis=_axis_ref(y_axis) if y_axis is not None else None,
        offset_units=(dx, dy), offset_mm=offset_mm, reasons=tuple(reasons),
    )


def _note_texts(view: SubView) -> list[tuple[str, str, tuple[str, ...], Box, float, str]]:
    """``此柱`` notes with same-line or next-line parenthetical continuations merged (last: layer)."""

    texts = top_level_texts(view)
    notes: list[tuple[str, str, tuple[str, ...], Box, float, str]] = []
    used: set[str] = set()
    for entity in texts:
        info = entity.text
        if NOTE_MARKER not in info.value or entity.handle in used:
            continue
        parts = [entity]
        height = info.height
        for other in texts:
            o = other.text
            if other.handle == entity.handle or other.handle in used or not o.value.startswith(("(", "（")):
                continue
            if abs(o.height - height) > 0.2 * height:
                continue
            same_line = abs(o.center[1] - info.center[1]) <= 0.3 * height and 0.0 <= o.box[0] - info.box[2] <= 1.5 * height
            next_line = abs(o.box[0] - info.box[0]) <= 1.0 * height and 0.0 <= info.box[1] - o.box[3] <= 1.5 * height
            if same_line or next_line:
                parts.append(other)
        for part in parts:
            used.add(part.handle)
        box = box_union(part.text.box for part in parts) or info.box
        notes.append((
            "".join(part.text.raw for part in parts),
            "".join(part.text.value for part in parts),
            tuple(part.handle for part in parts),
            box,
            height,
            entity.layer,
        ))
    return notes


def _bind_notes(
    view: SubView,
    outlines: Sequence[Outline],
    graph_for: Callable[[str], _LeaderGraph],
    point_tol: float,
) -> tuple[dict[int, list[ColumnNote]], list[ColumnNote]]:
    index = GridIndex([outline.bbox for outline in outlines] or [(0.0, 0.0, 0.0, 0.0)])

    def inside(point: Point) -> bool:
        return bool(outlines) and bool(_hits(outlines, index, point, point_tol))

    attached: dict[int, list[ColumnNote]] = {}
    unbound: list[ColumnNote] = []
    for raw, text, handles, box, height, layer in _note_texts(view):
        targets: dict[int, tuple[str, ...]] = {}
        tips = graph_for(layer).tips(box, LEADER_REACH * height, inside, max_length=NOTE_LEADER_MAX_LENGTH * height)
        for tip, chain, within in tips:
            if not within:
                continue
            for outline_index in _hits(outlines, index, tip, point_tol) if outlines else ():
                targets.setdefault(outline_index, chain)
        basis = "leader"
        if not targets and outlines:
            gaps = sorted((box_gap(box, outlines[i].bbox), i) for i in index.query(box, 6.0 * height))
            if gaps and gaps[0][0] <= 3.0 * height and (len(gaps) == 1 or gaps[1][0] >= RUNNER_UP_RATIO * max(gaps[0][0], 1e-9)):
                targets[gaps[0][1]] = ()
                basis = "nearest"
        chain_handles = tuple(dict.fromkeys(h for chain in targets.values() for h in chain))
        note = ColumnNote(raw=raw, text=text, handles=handles, leader_handles=chain_handles, basis=basis,
                          targets=len(targets))
        if not targets:
            unbound.append(note)
        for outline_index in targets:
            attached.setdefault(outline_index, []).append(note)
    return attached, unbound


def _side_bars(view: SubView, outline: Outline, height: float) -> tuple[RebarSpec, ...]:
    """Side-bar texts (``COLU-YW``) hugging an enlarged in-place section."""

    reach = 1.5 * height
    found: list[RebarSpec] = []
    for entity in view.sheet.query(pad_box(outline.bbox, reach), predicate=lambda e: e.text is not None):
        if entity.nested or entity.role != "column_side_bar" or not view.contains(entity):
            continue
        box = entity.text.box
        if box_gap(box, outline.bbox) > reach:
            continue
        cx, cy = box_center(box)
        beside = cy >= outline.bbox[1] and cy <= outline.bbox[3]
        found.append(parse_bars(*entity.text.spec, entity.handle,
                                position="h_side" if beside else "b_side"))
    return tuple(sorted(found, key=lambda bar: _hex(bar.handle or "0")))


# --------------------------------------------------------------------------- entry point


def read_column_plan(
    view: SubView,
    *,
    unit: UnitFactor | None = None,
    port: Any | None = None,
) -> ColumnPlanReading:
    """Column instances of one plan view (see the module docstring for the rules).

    The unit factor is ``unit`` when given, else ``project_unit_factor(port, view)`` when a
    ``port`` is given (the project-level factor readers should use: a view without scale
    text may then borrow a proven peer's), else ``unit_factor(view)`` (own evidence only).
    A view that is not a column plan returns before any project-level factor is computed
    (its ``unit`` is then ``unit`` or the view's own evidence).
    """

    column_view = view.view_type not in NON_COLUMN_PLAN_TYPES and view.kind in {"plan", "untitled"}
    if unit is not None:
        factor = unit
    elif port is not None and column_view:
        factor = project_unit_factor(port, view)
    else:
        factor = unit_factor(view)
    sheet = view.sheet
    scale = sheet.paper_scale or 1.0
    title = view.title.text if view.title is not None else None
    title_handles = view.title.handles if view.title is not None else ()
    base = dict(
        drawing_id=sheet.drawing_id, formal_number=sheet.formal_number, view_key=view.key,
        view_type=view.view_type, view_title=title, unit=factor,
    )
    outlines, open_groups, skipped = find_outlines(view.entities, tolerance=LOOP_TOLERANCE * scale)
    labels, wall = _labels(view)
    if not column_view:
        why = f"view_type:{view.view_type}" if view.view_type in NON_COLUMN_PLAN_TYPES else f"view_kind:{view.kind}"
        return ColumnPlanReading(status="not_a_column_plan", base_outlines=tuple(outlines),
                                 wall_column_marks=tuple(wall), reasons=(why,), **base)
    if not labels:
        reasons = ("no_column_family_marks", "only_wall_column_marks") if wall else ("no_column_family_marks",)
        return ColumnPlanReading(status="no_column_marks", base_outlines=tuple(outlines),
                                 wall_column_marks=tuple(wall), open_line_groups=tuple(open_groups),
                                 skipped_outline_entities=tuple(skipped), reasons=reasons, **base)
    point_tol = 0.05 * scale
    reach = ADJACENT_REACH * scale
    graphs: dict[tuple[str, str], _LeaderGraph] = {}

    def graph(kind: str, layer: str) -> _LeaderGraph:
        found = graphs.get((kind, layer))
        if found is None:
            if kind == "mark":
                accept = lambda entity: entity.role in MARK_LEADER_ROLES or entity.layer == layer  # noqa: E731
            else:
                accept = lambda entity: (  # noqa: E731
                    entity.role in NOTE_LEADER_ROLES or entity.layer in {DEFAULT_LAYER, layer}
                )
            found = graphs[(kind, layer)] = _LeaderGraph(view.entities, point_tol, accept)
        return found

    def mark_tips(label: MarkLabel, inside: Callable[[Point], bool]) -> list[tuple[Point, tuple[str, ...]]]:
        return graph("mark", label.layer).tips(
            label.block_box, LEADER_REACH * label.height, inside, max_length=MARK_LEADER_MAX_LENGTH * label.height,
        )

    kept: list[Outline] = []
    rejected: list[tuple[Outline, str]] = []
    exempt: set[int] = set()
    tables = _table_boxes(view, TABLE_CLUSTER_GAP * scale)
    for outline in outlines:
        if any(_inside(outline.bbox, box) for box in tables):
            rejected.append((outline, "inside_schedule_area"))
            continue
        if factor.proven:
            sides = sorted((outline.width * factor.mm_per_unit, outline.height * factor.mm_per_unit))
            if sides[0] < MIN_SECTION_MM or sides[1] > MAX_SECTION_MM:
                if sides[1] > MAX_SECTION_MM and _labelled_as_detail(view, outline, labels, factor, scale,
                                                                     reach, point_tol, mark_tips):
                    exempt.add(len(kept))
                    kept.append(outline)
                    continue
                rejected.append((outline, "size_out_of_range"))
                continue
        else:
            sides = sorted((outline.width / scale, outline.height / scale))
            if sides[0] < MIN_SECTION_PAPER_MM or sides[1] > MAX_SECTION_PAPER_MM:
                rejected.append((outline, "size_out_of_range_on_paper"))
                continue
        kept.append(outline)
    bindings, strays, label_of = _bind(kept, labels, mark_tips, reach=reach, point_tol=point_tol)
    sized_out = [outline for outline, why in rejected if why.startswith("size_out_of_range")]
    if sized_out:
        strays = [_stray_beside_sized_out(stray, sized_out, reach, point_tol, mark_tips) for stray in strays]
    notes, unbound_notes = _bind_notes(view, kept, lambda layer: graph("note", layer), point_tol)
    instances: list[ColumnInstance] = []
    for position, (outline, binding) in enumerate(zip(kept, bindings)):
        label = labels[label_of[position]] if position in label_of else None
        side_bars: tuple[RebarSpec, ...] = ()
        content: tuple[str, ...] = ()
        if label is not None and label.section is not None:
            side_bars = _side_bars(view, outline, label.height)
            content = _detail_content(view, outline, side_bars, point_tol)
        section, flags = _section(outline, factor, label, scale, content)
        if position in exempt and section.status != "detail_scale_outline":
            section = SectionSize(
                status="size_out_of_range", width_units=outline.width, height_units=outline.height,
                handles=factor.handles, reasons=("outline_size_out_of_range",),
            )
            flags = ("outline_size_out_of_range",)
        inline = None
        if label is not None and label.section is not None:
            inline_handles = (*label.block_handles[1:], *(bar.handle for bar in side_bars if bar.handle))
            inline = InlineAnnotation(
                section=label.section,
                longitudinal=label.longitudinal or RebarSpec(state="missing"),
                stirrup=label.stirrup or StirrupSpec(state="missing"),
                side_bars=side_bars,
                handles=tuple(dict.fromkeys(inline_handles)),
                block_box=label.block_box,
            )
        extra = list(flags)
        if outline.source == "line_loop":
            extra.append("outline_from_line_loop")
        if view.level_range is None:
            extra.append("elevation_range_unparsed")
        placement, placed_why = _in_place(view, outline, section, factor)
        instances.append(ColumnInstance(
            drawing_id=sheet.drawing_id, formal_number=sheet.formal_number, drawing_title=sheet.title,
            view_key=view.key, view_title=title, view_title_handles=title_handles,
            outline=outline, mark=binding, section=section, unit=factor,
            grid=_grid(view, placement or outline.center, factor, section, scale, placed_why),
            elevation_range=view.level_range, inline=inline,
            notes=tuple(notes.get(position, ())), flags=tuple(extra), placement=placement,
        ))
    reasons: tuple[str, ...] = ()
    if not instances:
        reasons = ("all_outlines_rejected",) if outlines else _no_outline_reasons(view, labels, scale)
    return ColumnPlanReading(
        status="read", instances=tuple(instances), rejected_outlines=tuple(rejected),
        stray_marks=tuple(strays), wall_column_marks=tuple(wall), unbound_notes=tuple(unbound_notes),
        open_line_groups=tuple(open_groups), skipped_outline_entities=tuple(skipped), reasons=reasons, **base,
    )


def _inside(inner: Box, outer: Box) -> bool:
    return inner[0] >= outer[0] and inner[1] >= outer[1] and inner[2] <= outer[2] and inner[3] <= outer[3]


def _table_boxes(view: SubView, gap: float) -> list[Box]:
    """One box per cluster of table-role lines (lines within ``gap`` of each other)."""

    boxes = [entity.bbox for entity in view.entities if entity.role == "table" and not entity.nested and entity.bbox]
    if not boxes:
        return []
    index = GridIndex(boxes)
    parent = list(range(len(boxes)))

    def find(item: int) -> int:
        while parent[item] != item:
            parent[item] = parent[parent[item]]
            item = parent[item]
        return item

    for position, box in enumerate(boxes):
        for other in index.query(box, gap):
            if other != position and box_gap(box, boxes[other]) <= gap:
                ra, rb = find(position), find(other)
                if ra != rb:
                    parent[max(ra, rb)] = min(ra, rb)
    groups: dict[int, list[Box]] = {}
    for position, box in enumerate(boxes):
        groups.setdefault(find(position), []).append(box)
    return [box_union(members) for _, members in sorted(groups.items())]


def _no_outline_reasons(view: SubView, labels: Sequence[MarkLabel], scale: float) -> tuple[str, ...]:
    """Why a view with column marks has no outline: closed shapes beside the marks on unmapped layers."""

    reach = 4.0 * ADJACENT_REACH * scale
    index = GridIndex([label.box for label in labels])
    layers: set[str] = set()
    for entity in view.entities:
        if entity.nested or entity.role is not None or entity.bbox is None:
            continue
        if not (entity.kind == "circle" or (entity.kind == "polyline" and entity.closed)):
            continue
        if any(box_gap(labels[i].box, entity.bbox) <= reach for i in index.query(entity.bbox, reach)):
            layers.add(entity.layer)
    reasons = ["no_outlines_on_column_layers"]
    if layers:
        reasons.append("outlines_on_unmapped_layers:" + ",".join(sorted(layers)))
    return tuple(reasons)


__all__ = [
    "ADJACENT_REACH",
    "BOUND_STATES",
    "DETAIL_SCALES",
    "JOINT_TOLERANCE_M",
    "LEVEL_TOLERANCE_M",
    "LOOP_TOLERANCE",
    "MARK_LEADER_MAX_LENGTH",
    "MAX_SECTION_MM",
    "MIN_SECTION_MM",
    "NOTE_LEADER_MAX_LENGTH",
    "RUNNER_UP_RATIO",
    "SECTION_TOLERANCE_MM",
    "STATE_AMBIGUOUS",
    "STATE_BOUND_ADJACENT",
    "STATE_BOUND_LEADER",
    "STATE_UNLABELED",
    "AxisRef",
    "BarPart",
    "ColumnInstance",
    "ColumnNote",
    "ColumnPlanReading",
    "GridPosition",
    "InlineAnnotation",
    "LevelBound",
    "MarkBinding",
    "MarkCandidate",
    "MarkLabel",
    "NamedLevel",
    "Outline",
    "RangeRelation",
    "RebarSpec",
    "SectionSize",
    "SectionSpec",
    "StirrupSpec",
    "StrayMark",
    "annotation_kind",
    "annotation_stack",
    "find_outlines",
    "grade_token",
    "level_bounds",
    "level_range_dict",
    "named_levels",
    "ordered_ends",
    "parse_bars",
    "parse_section",
    "parse_stirrup",
    "read_column_plan",
    "relate_ends",
    "relate_ranges",
    "top_level_texts",
]
