"""LLM assist tasks of the column and slab readers (design 5.1, 5.2; work package WP-E).

A1 ``structure.level_alias``
    A level name written without a number that rule R3 cannot resolve (column schedule
    ``22.450-楼梯屋面``, view title ``楼梯、电梯机房屋面现浇板配筋图``) is matched to a row of
    the project level table.
A2 ``structure.slab_note_clause``
    A slab-note sentence that no reader rule consumed is split into scope + value.

Two steps: this module only builds candidates and verifies answers. It calls no model
(``AssistRunner`` does, driven by ``assist.resolve``), writes nothing and never touches
Ground; an accepted item is a proposal for a read-only overlay. Candidate builders are
pure: they read presenter-view sheets through the reader library (and, for A1, the
project skeleton) and return new objects.

A1 — level alias
- Inputs (``LevelAliasInputs``) are injectable. ``level_alias_inputs(port)`` builds them
  from the project skeleton (K1): the closed options are the skeleton levels carrying a
  number; the questions are the names the skeleton leaves ``unresolved`` (R3 found no
  single number for the exact name), as column-schedule range ends and view-title ends.
  Names R3 resolves (``主屋面``) never reach the model.
- One call per project. The model answers per mention: ``bind`` (one or more level ids,
  each optionally limited to an axis range ``axis_from``–``axis_to``), ``not_stated``,
  ``several`` (with candidate ids) or ``no_match``. Code applies the answer to every unit
  of the mention: a schedule row (one segment of one mark) or a block of a titled view
  (one zone it draws), and checks it there.
- Binding checks, first failure wins: ``option_not_in_closed_set``, ``frame_mismatch``
  (option of another axis frame), ``nature_mismatch`` (not a structural level),
  ``name_differs_from_level_name`` (the level is named, and neither name abbreviates the
  other: ``楼梯屋面`` may take ``楼电梯屋面`` but not ``主屋面``), ``role_mismatch`` (a name
  with 基础 takes a foundation level; one with 屋面 / 楼面, or a plan title naming its
  floor, takes a floor or roof level),
  ``axis_range_incomplete``, ``axis_not_in_frame``, ``axis_orientation_mixed``,
  ``axis_outside_level_zone`` (the range is not inside a zone of the level),
  ``contradicts_r3_exact_name`` (the exact name is written with other numbers). Two
  bindings of one answer naming different levels over overlapping ranges are both
  ``conflict`` (also when one of them failed a check): neither is used.
- Schedule rows: the mark's positions on the column plans of the frame (code-located, by
  coordinates between the range's two axes) must all lie in one binding's range (else
  ``outside_binding_scope`` / ``split_across_bindings``, abstained); a mark drawn on no
  column plan stays ``mark_not_on_plans``. These three list the levels bound for the name
  as candidates with a note (cross-sheet 乙1: KZ-15, KZ-36 stay candidates). Then
  ``breaks_range_order`` (the bound number
  must keep the segment's other end below / above it) and the plan check: the mark must
  stand on a column plan whose title has the bound number at the same end
  (``mark_not_on_level_view``) and on no column plan lying wholly beyond it
  (``mark_continues_beyond_level``: a column bound to 26.200 must not appear on the
  26.20–31.60 plan).
- Title blocks: the zone must lie inside a zone of the level (``zone_mismatch``), keep a
  range title ordered (``breaks_range_order``), agree with the number of every axis-scoped
  elevation note of the same drawing over that zone (``contradicts_sheet_note``) and, for
  a plan title naming its floor, not land on a level that another plan of the same kind
  already draws over that zone (``level_has_own_view``: 屋面梁配筋图 is not 18.850, which
  has 标高18.850m处楼面梁配筋图).
- A level the skeleton places in rooms only (``zone_status`` ``room_only``: 卫生间 7.700,
  电梯机房 22.450) is never bound, whatever the name: ``room_only_level``, abstained with
  the level as a candidate and the note 仅房间，位置未定.
- ``elevation_kind`` is decided by code: the nature of the bound level, or ``architectural``
  when a note or level of architectural nature writes the same number where the unit is
  (any of the mark's positions for a row, the title's zone for a title). Limit: a statement
  the skeleton places in no zone (neither it nor its level has ``zone_ids``) marks no unit,
  since where it holds cannot be told; both slope notes of this project have zones
  (3B62C 1-2/A-G, 3BD71 9-10/A-B and 9-10/F-G). An architectural number
  is never taken for a structural one (cross-sheet decision 4). A schedule row keeps its
  scoped binding, marked: ``elevation_kind`` ``architectural``, flag
  ``architectural_elevation``, the statement in ``kind_statements`` and its handles in the
  evidence (design 5.1, 9.1: 楼梯屋面 is 26.200 on 1–2 and 31.600 on 9–10, 建筑找坡). A
  title would give the drawn floor that number as its structural elevation (cross-sheet
  乙2), so it is a candidate only: ``value_kind_mismatch``, note
  ``数值与 11/33 图名一致，性质为建筑找坡标高，待确认``.
- Abstentions: ``not_stated``, ``several_candidates`` (payload lists the candidate level
  ids), ``no_matching_level``, ``value_kind_mismatch``, ``room_only_level``, plus the
  runner's ``no_decision``.
- ``level_alias_overlay(outcome, candidates)`` is the JSON-ready result shared by the
  column extractor (rows by ``subject_ref``), ``extract.storey_elevation_system`` (title
  blocks) and the compile-time ``level_elevation`` gaps (``by_name``). Its ``bindings``
  have the name-keyed shape ``{value_m, axis_from, axis_to, elevation_kind, handles,
  assist_ref}``; a title binding also carries ``drawing_id``, ``formal_number``,
  ``zone_id`` and ``zone`` and holds on that drawing and zone only. Accepted payloads carry
  the same keys, plus ``level_id`` and the unit. Abstentions (``not_stated``,
  ``candidates_found``) exist in a live outcome only: the proposal store keeps accepted
  items.

A2 — slab note clause
- Input: a drawing's ``SlabField.unparsed_clauses`` (production, with the pieces the reader
  did not understand and why; neither is shown to the model) or explicit clauses
  (``trigger_note_clauses``: every 标高 / 板厚 / ``h=`` sentence, for evaluation).
- One call per drawing. Per part of a clause: ``quantity`` (``top_elevation`` |
  ``slab_thickness`` | ``other``), ``value_text``, ``scope_kind`` (``default`` | ``room``
  | ``axis_range`` | ``other``), ``scope_texts``, ``axis_from`` / ``axis_to``.
- Checks: ``value_pattern_mismatch``, ``value_not_verbatim`` (shared V5: fragments, range
  ends, comparators and approximations are refused; a written range is carried whole as
  ``22.500-23.000`` or ``22.500～23.000``; a relative elevation only with its base and in
  metres, ``H-0.050``: ``H-50`` is refused). Numbers are read as the shared checks fold
  them (``２６．２００``, ``−0.050``). Then, where the value is written (a number written
  twice holds when one of its places passes). The clause's numbers are its values: axis
  labels, a mark's digits (``LB1``, ``C30``) and conditions (``大于4.5m``, ``≥3.9``,
  ``4m``) are words. What is written for a value is its piece (between separators) with
  the pieces without a number before it (``跨度大于4.5m的板,板厚150``); a bracket right
  after it (its unit allowed) belongs to the next number only when that number is of the
  same kind and the bracket names no base (``板厚120(卫生间100)``); a next piece starting
  with 即 / 比 …, or holding no number but ±0.000, is read with it.
  ``relative_value_without_base`` (``-0.050`` read out of ``H-0.050``; before it a
  difference word — 比, 降, 高出, 差, 下调, 低0.050 — or a second base:
  ``板面标高为楼面标高-0.050``, ``结构标高=建筑标高-0.050``, ``为本层标高-0.050``; after it
  in its piece a base — 楼面, 本层, 完成面, 建筑 (not 建筑找坡), ±0.000 — or 相对 / 低于 /
  高出 / 以下 / 以…计 / 以…为准 / 差 / 下调: ``-0.050(相对本层楼面)``, ``-0.050,即降板50``,
  ``-0.050,以本层楼面为准``, ``0.300,高出屋面``),
  ``quantity_word_missing`` (a thickness needs 厚 or ``h=`` before it and an elevation
  标高, unless the clause opens with a 厚 / 标高 heading), ``beam_top_elevation`` (梁顶标高),
  ``other_member_value`` (what an elevation measures names a member — 梁面, 板底, 柱顶,
  女儿墙顶, 基础, 面层 —, a member's mark (``KL3``, ``KZ1``; not ``C30`` nor a slab's ``LB1``)
  or a top that is not the slab's (反坎顶); what a thickness measures is not the slab
  (…板), the floor's words or a place: 回填层厚, 保温层厚, 墙厚, 垫层厚),
  ``scope_not_place`` (a room scope holding an axis, a mark, a member, a condition, a
  qualifier — 仅, 局部, 跨度, 图示 … — or a default or exception phrase, or neither a plan
  label nor, once the floor's words are out, ending like a place: 结构标高, 1-2轴卫生间,
  卫生间悬挑板, 屋顶), ``scope_not_default`` / ``scope_not_paired`` — the whitelist: once
  the answer's place (a default's 其余 / 未注明 …, 除…外 / 楼梯间以外 and 本图范围 /
  本层范围; a room part's scope texts; an axis part's axis expressions within its range, not
  its scope texts), 图示 / 之间 / 范围 for a room or axis part, ``(含…)`` / ``(不含…)``
  brackets, the value's unit, the floor's own words (板, 现浇板, 板面, 板厚度, 楼板面, 结构,
  建筑, 找坡, 标高, 厚, ``h=``, mm, 混凝土, ``C30``, 均为 …; a default's 楼面 not on a roof's
  plan, its 屋面 only on one; 顶板 only on a roof's plan or one naming 顶板), 降板 for a
  relative value, the view title's words of two characters or more (room or axis parts; a
  thickness's member word before 板 — 雨篷板, 楼梯板 — never) and punctuation are taken out
  of what is written for the value, nothing may remain — 悬挑板, 人防区, 主楼, 局部, 个别,
  跨度大于4.5m, 图示范围, ▲, ``(+)``, a mark, another room or axis; a condition in the
  pieces after the value is never explained either. A room or axis scope must also be
  written in the text since the previous number (``卫生间7.700,其余7.750`` gives 卫生间 to
  7.700 only). Then ``scope_missing``, ``scope_not_verbatim``,
  ``axis_range_incomplete``, ``axis_not_in_evidence`` (the clause does not write that
  axis range), ``axis_not_on_drawing``, ``axis_orientation_mixed``, ``duplicate_id``,
  ``unknown_id``. Abstained: ``not_a_slab_value`` (quantity other), ``scope_other``,
  ``respective_scopes`` (a room or axis part of a clause with 分别: which place takes which
  number is not checked), ``member_in_bracket`` (the value's own bracket names a member
  or a mark: ``7.700(KL3顶)``), ``several_defaults`` (another number of the kind with a
  different value names no place either: ``现浇板h=120,屋面板h=150``),
  ``words_after_value`` (the pieces without a number after the value's say more than
  remarks — 详见结施, 配筋见平面图, 梁顶与板顶平齐; not 如图所示, 详见图示, 附加板 — and the
  whitelist: ``板厚150,用于卫生间``), ``far_from_view_elevation`` (an absolute elevation
  more than ``VIEW_ELEVATION_TOL_M`` = 1.5 m from every elevation of its view title,
  whatever the words, or held in a piece the reader found far from the view's level).
- The whole clause, once its parts are judged: the accepted parts abstain
  ``number_unanswered`` when a number of the clause that is a value is not where one of them
  holds (``结构标高:7.750,卫生间降板50`` answered with 7.750 alone), and
  ``reader_piece_unanswered`` when a piece the reader did not understand holds none's value,
  room or axis range and is not only remarks.
- ``elevation_kind`` comes from the words of the sentence piece holding the value
  (``9-10轴…结构标高28.250,屋面建筑找坡`` is structural); without any, from the slope
  method of the clause when it names only one.
- Room scopes are located by code (exact plan label, as the slab reader does): a scope the
  drawing does not label is accepted with ``binding`` ``scope_unlocated`` — the honest
  "scope cannot be told on this drawing", never an invented area.

Both tasks declare thinking ``max`` (``THINKING``; owner decision 2026-11-11, architecture
3.15: assist tasks run at max, in background jobs, so a synchronous ``assist.resolve``
refuses them with ``budget_too_small_for_level``). ``LevelAliasTask(thinking="off")`` etc.
exist for comparisons. Neither is enabled by default (design: a new task stays off until
it passes its gates).
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, NamedTuple

from cdm_ir.llm.assist import (
    AssistBudget,
    AssistCandidates,
    AssistItemResult,
    AssistOutcome,
    CheckName,
    Checks,
    ExpectedItem,
    ItemState,
    ReasonCode,
    SchemaTask,
    check_axis_range,
    check_number_verbatim,
    check_pattern,
    check_text_substring,
    check_verbatim,
    find_duplicates,
    level_budget,
    value_matches,
)
from cdm_ir.llm.assist.values import CLEAN, axis_expressions, normalise, normalise_value
from cdm_ir.llm.assist.verify import ELEVATION_PATTERN, STRAY_PREFIX

from .levels import level_name_key
from .slab_notes import (
    APPLICABLE_ELEVATION_KINDS,
    BINDING_AXIS_LOCATED,
    BINDING_LABELS_FOUND,
    BINDING_UNLOCATED,
    FLAG_IMPLAUSIBLE_THICKNESS,
    MEMBER_SLAB_STEMS,
    KIND_ARCHITECTURAL,
    KIND_ARCHITECTURAL_SLOPE,
    KIND_SLAB_TOP,
    KIND_STRUCTURAL,
    KIND_STRUCTURAL_SLOPE,
    KIND_UNSPECIFIED,
    QUANTITY_THICKNESS,
    QUANTITY_TOP_ELEVATION,
    SCOPE_AXIS_RANGE,
    SCOPE_ROOM,
    SLAB_THICKNESS_RANGE_MM,
    UNPARSED_FAR_FROM_LEVEL,
    SlabField,
    note_clauses,
    owner_handle,
    read_slab_notes,
)
from .subviews import SubView

LEVEL_ALIAS_TASK_ID = "structure.level_alias"
LEVEL_ALIAS_PROMPT_VERSION = "la-4"
LEVEL_ALIAS_RULES_VERSION = "la-rules-4"
NOTE_CLAUSE_TASK_ID = "structure.slab_note_clause"
NOTE_CLAUSE_PROMPT_VERSION = "nc-1"
NOTE_CLAUSE_RULES_VERSION = "nc-rules-6"
OVERLAY_VERSION = "column-slab-assist/2"
THINKING = "max"

LEVEL_TOL_M = 0.0005
ON_AXIS_TOL_MM = 500.0  # an eccentric column centre this close to an axis stands on it
VIEW_ELEVATION_TOL_M = 1.5  # an absolute A2 elevation further from its view title's is not the view's
STRUCTURAL = "structural"
ARCHITECTURAL = "architectural"
ROOM_ONLY = "room_only"
MAX_SAID_PER_LEVEL = 4
MAX_POSITIONS_SHOWN = 8
MAX_ROOM_LABELS = 30

UNIT_SCHEDULE_ROW = "schedule_row"
UNIT_TITLE_BLOCK = "title_block"
MENTION_SCHEDULE = "schedule_range"
MENTION_TITLE = "view_title"

DECISION_BIND = "bind"
DECISION_NOT_STATED = "not_stated"
DECISION_SEVERAL = "several"
DECISION_NO_MATCH = "no_match"

# A1 reason codes (the shared ones come from ReasonCode).
FRAME_MISMATCH = "frame_mismatch"
NATURE_MISMATCH = "nature_mismatch"
AXIS_RANGE_INCOMPLETE = "axis_range_incomplete"
AXIS_NOT_IN_FRAME = "axis_not_in_frame"
AXIS_ORIENTATION_MIXED = "axis_orientation_mixed"
AXIS_OUTSIDE_LEVEL_ZONE = "axis_outside_level_zone"
CONTRADICTS_R3 = "contradicts_r3_exact_name"
NAME_DIFFERS = "name_differs_from_level_name"
ROLE_MISMATCH = "role_mismatch"
LEVEL_HAS_OWN_VIEW = "level_has_own_view"
BREAKS_RANGE_ORDER = "breaks_range_order"
MARK_NOT_ON_LEVEL_VIEW = "mark_not_on_level_view"
MARK_CONTINUES_BEYOND = "mark_continues_beyond_level"
ZONE_MISMATCH = "zone_mismatch"
CONTRADICTS_SHEET_NOTE = "contradicts_sheet_note"
NOT_STATED = "not_stated"
SEVERAL_CANDIDATES = "several_candidates"
NO_MATCHING_LEVEL = "no_matching_level"
OUTSIDE_BINDING_SCOPE = "outside_binding_scope"
SPLIT_ACROSS_BINDINGS = "split_across_bindings"
MARK_NOT_ON_PLANS = "mark_not_on_plans"
VALUE_KIND_MISMATCH = "value_kind_mismatch"
ROOM_ONLY_LEVEL = "room_only_level"

# A1 flag: the drawings state the bound number at this place as an architectural elevation.
FLAG_ARCHITECTURAL = "architectural_elevation"
NOTE_ROOM_ONLY = "仅房间，位置未定"
_UNPLACED_NOTE = {
    MARK_NOT_ON_PLANS: "柱号不在任何柱平面图上，位置未定",
    OUTSIDE_BINDING_SCOPE: "柱位不在任何绑定的轴范围内",
    SPLIT_ACROSS_BINDINGS: "柱位分属两个绑定的轴范围",
}

# A2 reason codes.
RELATIVE_WITHOUT_BASE = "relative_value_without_base"
SCOPE_MISSING = "scope_missing"
SCOPE_NOT_VERBATIM = "scope_not_verbatim"
SCOPE_NOT_DEFAULT = "scope_not_default"
SCOPE_NOT_PAIRED = "scope_not_paired"
QUANTITY_WORD_MISSING = "quantity_word_missing"
BEAM_TOP_ELEVATION = "beam_top_elevation"
OTHER_MEMBER_VALUE = "other_member_value"
AXIS_NOT_ON_DRAWING = "axis_not_on_drawing"
NOT_A_SLAB_VALUE = "not_a_slab_value"
SCOPE_OTHER = "scope_other"
RESPECTIVE_SCOPES = "respective_scopes"
MEMBER_IN_BRACKET = "member_in_bracket"
SEVERAL_DEFAULTS = "several_defaults"
WORDS_AFTER_VALUE = "words_after_value"
FAR_FROM_VIEW_ELEVATION = "far_from_view_elevation"
SCOPE_NOT_PLACE = "scope_not_place"
NUMBER_UNANSWERED = "number_unanswered"
READER_PIECE_UNANSWERED = "reader_piece_unanswered"

# Gap statuses of the overlay (cross-sheet design §8 vocabulary).
GAP_PROPOSAL = "proposal_available"
GAP_NOT_STATED = "not_stated"
GAP_CANDIDATES = "candidates_found"
GAP_UNRESOLVED = "unresolved"
GAP_NOT_RUN = "not_run"

_A1 = "level_alias"
_A2 = "note_clause"
_ABSTAIN = "abstain"  # an A2 place that passes its checks but cannot be told, with the reason

ELEVATION_RANGE_PATTERN = r"[-+]?\d{1,3}\.\d{3}\s?[-~]\s?[-+]?\d{1,3}\.\d{3}"
# A relative elevation is in metres: H-0.050, never H-50.
RELATIVE_ELEVATION_PATTERN = r"[A-Za-z]\s?[-+]\s?\d{1,3}\.\d{1,3}"
THICKNESS_PATTERN = r"\d{2,3}"
_RANGE_RE = re.compile(r"\s*([-+]?\d{1,3}\.\d{3})\s*[-~]\s*([-+]?\d{1,3}\.\d{3})\s*")
_RELATIVE_RE = re.compile(r"\s*([A-Za-z])\s*([-+]\s*\d{1,3}\.\d{1,3})\s*")
_CJK_LABEL_RE = re.compile(r"^[\u4e00-\u9fff]{2,12}$")
_SEGMENT_RE = re.compile(r"[,，;；。]")
_NUMBER_RUN_RE = re.compile(r"\d+(?:\.\d+)?")
_MARK_LETTER_RE = re.compile(r"[A-Za-z]")
# A number that sets a condition (跨度大于4.5m, ≥3.9, 4m) rather than giving a value.
_CONDITION_BEFORE_RE = re.compile(r"(?:大于|小于|超过|不小于|不大于|不超过|≥|≤|>|<)\s*$")
_CONDITION_AFTER_RE = re.compile(r"\s*(?:m(?![mA-Za-z²])|米)")
_CONDITION_RE = re.compile(
    r"(?:大于|小于|超过|不小于|不大于|不超过|≥|≤|>|<)\s*\d|(?<![\d.])\d+(?:\.\d{1,2})?(?!\d)\s*(?:m(?![mA-Za-z²])|米)"
)
_ELEVATION_NUMBER_RE = re.compile(r"\d{1,3}\.\d{3}")
_THICKNESS_NUMBER_RE = re.compile(r"\d{2,3}")
# The value's own unit, matched on the raw text as well (full-width ｍ).
_UNIT_RE = {
    QUANTITY_TOP_ELEVATION: re.compile(r"\s*(?:[mｍ](?![mｍA-Za-zＡ-Ｚａ-ｚ])|米)"),
    QUANTITY_THICKNESS: re.compile(r"\s*(?:[mｍ]{2}(?![A-Za-zＡ-Ｚａ-ｚ])|毫米)"),
}
_LETTER_BASE_RE = re.compile(r"[A-Za-z]\s*$")
_H_EQUALS_RE = re.compile(r"(?<![A-Za-z])[hH]\s*=\s*$")
_HEADER_RE = re.compile(r"^\s*[\u4e00-\u9fff]{0,6}?(标高|厚)\s*[:：]")
_ELEVATION_WORD_RE = re.compile(r"标高")
_THICKNESS_WORD_RE = re.compile(r"厚|(?<![A-Za-z])[hH]\s*=")
_ROOM_SUFFIXES = "间室房井厅库道台梯篷池坑廊"
_ROOM_SUFFIX_RE = re.compile(f"[{_ROOM_SUFFIXES}]$")
_PLACE_END_RE = re.compile(f"[{_ROOM_SUFFIXES}区楼轴]$")
# Words that make a value the default of the floor (with 部分 / 房间 … after them), and the
# places 除卫生间外 / 楼梯间以外 / 卫生间除外 take out of it.
_DEFAULT_PHRASE_RE = re.compile(r"(?:其余|其他|其它|未注明|未特殊注明|未特别注明|未标注)的?(?:部分|房间|部位|区域|位置|处|板块|者)?")
_EXCEPT_RE = re.compile(f"除[^,，;；。]{{0,60}}?外|[\u4e00-\u9fff]{{0,4}}[{_ROOM_SUFFIXES}](?:以外|除外)")
# The whitelist: the only words the value's piece may hold besides the answered scope — the
# floor, its slabs, the quantity, the concrete and the filler of a note.
_FLOOR_WORD_RE = re.compile(
    "|".join(sorted((
        "平面图中", "平面图", "图中", "本图", "本层", "现浇", "钢筋混凝土", "混凝土", "强度等级", "楼板面", "楼板",
        "板顶面", "板面", "板顶", "顶面", "板厚度", "板厚", "厚度", "楼面", "屋面", "结构", "建筑", "找坡", "标高", "均为",
        "全部", "所有", "一律", "统一", "采用", "板", "厚", "均", "为", "是", "取", "按", "见", "的",
    ), key=len, reverse=True))
    + r"|(?<![A-Za-z])(?:[hH]\s*=|mm(?![A-Za-z])|C\d{2}(?!\d))"
)
# Words marking out an area (图示, 之间, 范围): a room or an axis range explains them, a
# default only as the whole drawing (本图范围, 全图范围, 本层范围).
_RANGE_WORD_RE = re.compile("图示|之间|范围内|范围")
_WHOLE_RANGE_RE = re.compile("(?:本图|全图|本层)范围内?")
# 楼面 on a roof's plan and 屋面 on any other (标高7.750m处…, 二层…) are another level than
# the view's; 顶板 is the view's own only on a roof's plan or one naming 顶板 (地下室顶板…).
_ROOF_TITLE_RE = re.compile("屋面|屋顶")
_TOP_SLAB_TITLE_RE = re.compile("顶板|屋面|屋顶")
# Words that, right before 板, make a member slab (1-2轴雨篷板): never the range's or the
# room's floor slab, whatever the title repeats.
_MEMBER_SLAB_RE = re.compile(f"(?:{'|'.join(MEMBER_SLAB_STEMS)})(?=板)")
# What makes a room scope no place: a qualifier or condition (仅卫生间, 跨度大的卫生间,
# 局部卫生间), as the slab reader's room names exclude them.
_NOT_PLACE_RE = re.compile(
    "挑|跨|升高|抬高|低于|高于|相对|局部|部分|个别|范围|之间|图示|阴影|填充|以上|以下|大于|小于|超过|仅|用于|适用|较|的"
)
# A symbol marking an area, kept or lost in extraction: a bracket holding only punctuation
# (图中(+), 图中[ ]) and, for a default, a lone + or / (图中/板厚).
_EMPTY_BRACKET_RE = re.compile(r"[(\[【][^)\]】\w]*[)\]】]")
_LONE_MARK_RE = re.compile(r"(?<![A-Za-z0-9])[+/](?![0-9])")
# 1轴至3轴: the 至 / 到 between two axis expressions of the range (marked \0 once taken out).
_AXIS_JOIN_RE = re.compile(r"(?<=\x00)\s*[至到]\s*(?=\x00)")
# Remarks a note adds after a value, saying nothing about where it holds: 详见结施, 做法见图集,
# 楼面做法见建施, 配筋见平面图所示, 钢筋双层双向, 板底钢筋见图, 梁顶与板顶平齐. 见 / 详见 count
# only with the document they point to, and 见图 / 如图 only for the bars: 如图所示, 详见图示,
# 图中所示 may point at an area; 板底 and 附加 are remarks only with the bars (屋面板底, 附加板).
_REMARK_RE = re.compile(
    "(?:详见|参见|另见|见|详)(?:结构总说明|施工总说明|设计总说明|总说明|说明|图集|附图|节点详图|详图|大样图|大样|结施|建施|平面图|图纸)(?:所示)?"
    "|(?:板底|板面|板顶)?(?:附加)?(?:钢筋|配筋|分布筋|(?<=附加)筋)(?:(?:详见|见)图|如图所示|如图)?|"
    + "|".join(sorted((
        "梁顶与板顶平齐", "板顶与梁顶平齐", "结构总说明", "总说明", "说明", "双层双向", "锚入梁内", "锚入", "预埋件", "预留洞口",
        "楼面做法", "地面做法", "屋面做法", "建筑做法", "做法", "大样", "详图", "图集", "图纸", "平面图", "结施", "建施",
        "施工时注意", "施工", "注意", "要求", "平齐",
    ), key=len, reverse=True))
)
_FILLER_RE = re.compile(r"[\s:,;。、|()\[\]【】=~\-±+./]")
_SUNKEN_SLAB_RE = re.compile(r"降板|沉箱|降")  # what a relative value (H-0.050) is written for
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")
_TITLE_ELEVATION_RE = re.compile(r"标高\s*([-+]?\d{1,3}(?:\.\d{1,3})?)")
_INCLUSION_RE = re.compile(r"\(\s*不?(?:含|包括|包含)")
# What a 标高 / 厚 measures when it is not the slab: 梁面标高, 板底标高, 柱顶标高, 墙厚, 垫层厚;
# a member's mark (KL3; not C30, nor LB1 / WB2 of a slab) and a top that is not the slab's.
_MEMBER_RE = re.compile(r"梁|柱|墙|板底|基础|承台|垫层|保护层|面层|找平层")
_MARK_RE = re.compile(r"(?<![A-Za-z])([A-Za-z]{1,4})\d+(?![\d区轴])")
_TOP_NOT_SLAB_RE = re.compile(r"(?<!板)顶(?![板层])")
_SUBJECT_STOP_RE = re.compile(r"[,，;；。:：、()（）\s]|(?<![A-Za-z\d.])\d+(?:\.\d+)?")
# 比楼面低 / 降板 / 高出 / 下调: the number is a difference, not an elevation (标高 and 最低点 are not).
_RELATIVE_WORD_RE = re.compile(r"比|较|降|升|抬|下沉|低于|高于|高出|差|[上下]调|(?<!标)[低高]\s*$")
# A second base: after the clause's own 标高 (为楼面标高-0.050, =建筑标高-0.050), right before
# the number (为本层-0.050) or after it in its piece (-0.050(相对本层楼面), 7.700建筑, 0.050以下).
_SECOND_BASE_RE = re.compile(r"标高|楼面|本层|楼层|建筑(?!找坡)|完成面|地面")
_BASE_BEFORE_RE = re.compile(r"(?:为|=|同|按|取|即)\s*(?:楼面|本层|楼层|完成面|地面|建筑(?!找坡))[\u4e00-\u9fff]{0,4}\s*$")
_BASE_WORD_RE = re.compile(r"楼面|本层|楼层|完成面|地面|建筑(?!找坡)|±\s*0\.000")
_AFTER_RELATIVE_RE = re.compile(r"相对|低于|高于|高出|降|升|下沉|以下|以上|以[\u4e00-\u9fff]{1,8}(?:计|为准)|差|[上下]调")
# A next piece that glosses the value (-0.050,即降板50; -0.050,比楼面低50) or holds no
# number but ±0.000 (-0.050,以本层楼面为准; -0.050,本层楼面为±0.000) is read with it.
_GLOSS_RE = re.compile(r"\s*(?:即|亦即|也即|比|较|相对|低于|高于)")
_ZERO_LEVEL_RE = re.compile(r"±\s*0\.000")

_NATURE_LABEL = {"structural": "结构标高", "architectural": "建筑标高", "bottom": "底标高"}
_ROLE_LABEL = {"floor": "楼面", "roof": "屋面", "foundation": "基础", "member_level": "构件标高"}
_AXIS_ORIENTATION = {"vertical": "x", "horizontal": "y"}
_FLOOR_ROLES = frozenset({"floor", "roof"})
_FOUNDATION_ROLES = frozenset({"foundation"})
_COLUMN_VIEW_TYPES = frozenset({"column_plan", "column_schedule"})
_SOURCE_LABEL = {
    "view_title": "图名",
    "schedule_range": "柱表",
    "slab_note": "板说明",
    "beam_note": "梁说明",
    "foundation_note": "基础说明",
    "bottom_note": "说明",
}
_SOURCE_ORDER = {"view_title": 0, "slab_note": 1, "beam_note": 1, "foundation_note": 2, "bottom_note": 2}
_END_LABEL = {
    (MENTION_SCHEDULE, "upper"): "柱表标高段的上端",
    (MENTION_SCHEDULE, "lower"): "柱表标高段的下端",
    (MENTION_TITLE, "at"): "图名标高",
    (MENTION_TITLE, "upper"): "图名标高范围的上端",
    (MENTION_TITLE, "lower"): "图名标高范围的下端",
}


# --------------------------------------------------------------------------- shared helpers


def _digest(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _cad(drawing_id: str, handle: str) -> str:
    return f"cad:{drawing_id}:{handle}"


def _value_text(value: float) -> str:
    return "±0.000" if abs(value) < LEVEL_TOL_M else f"{value:.3f}"


def _same(a: float | None, b: float | None) -> bool:
    return a is not None and b is not None and abs(a - b) <= LEVEL_TOL_M


class _Refs:
    """Alias → real ref table of one candidate set (aliases never shown to the model)."""

    def __init__(self, prefix: str) -> None:
        self.prefix = prefix
        self.by_ref: dict[str, str] = {}

    def add(self, ref: str) -> str:
        if ref not in self.by_ref:
            self.by_ref[ref] = f"{self.prefix}{len(self.by_ref) + 1}"
        return ref

    def table(self) -> dict[str, str]:
        return {alias: ref for ref, alias in self.by_ref.items()}


# --------------------------------------------------------------------------- A1 inputs


@dataclass(frozen=True)
class AxisFrame:
    """An axis frame: labels in frame order (an annex frame of unlabelled views has none) and,
    when known, the frame coordinate of each label (mm, same order)."""

    frame_id: str
    name: str
    x_labels: tuple[str, ...]
    y_labels: tuple[str, ...]
    x_coords_mm: tuple[float, ...] = ()
    y_coords_mm: tuple[float, ...] = ()

    def locate(self, label: str | None) -> tuple[str, int] | None:
        if not label:
            return None
        if label in self.x_labels:
            return "x", self.x_labels.index(label)
        if label in self.y_labels:
            return "y", self.y_labels.index(label)
        return None

    def coord(self, orientation: str, index: int) -> float | None:
        labels = self.x_labels if orientation == "x" else self.y_labels
        coords = self.x_coords_mm if orientation == "x" else self.y_coords_mm
        return coords[index] if len(coords) == len(labels) and 0 <= index < len(coords) else None


@dataclass(frozen=True)
class ZoneLabels:
    """A plan zone by its axis labels (None: not limited, or unlabelled)."""

    zone_id: str
    frame_id: str
    x_range: tuple[str, str] | None
    y_range: tuple[str, str] | None

    def text(self) -> str:
        if self.x_range is None and self.y_range is None:
            return "全图"
        x = "-".join(self.x_range) if self.x_range else "全部"
        y = "-".join(self.y_range) if self.y_range else "全部"
        return f"{x}/{y}"


@dataclass(frozen=True)
class LevelSaid:
    """A place a level number is written (skeleton ``LevelSource`` with status ``stated``)."""

    drawing_id: str
    formal_number: str
    view_key: str | None
    source_kind: str
    text: str
    handles: tuple[str, ...]
    value_m: float | None
    nature: str
    scope_kind: str | None = None
    zone_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class LevelOption:
    """A closed option: a level of the table with a number. ``zone_status`` as the skeleton
    gives it: ``room_only`` levels hold only in rooms a note names, at no known place."""

    level_id: str
    frame_id: str
    value_m: float
    names: tuple[str, ...]
    nature: str
    role: str | None
    zone_ids: tuple[str, ...]
    value_range_m: tuple[float, float] | None
    said: tuple[LevelSaid, ...]
    zone_status: str | None = None


@dataclass(frozen=True)
class MarkPlacement:
    """A column mark drawn on a column plan: nearest frame axis labels and, when the view is
    registered, the frame coordinates of its centre (code-located)."""

    mark_key: str
    mark: str
    drawing_id: str
    formal_number: str
    view_key: str
    frame_id: str | None
    x_label: str | None
    y_label: str | None
    x_mm: float | None = None
    y_mm: float | None = None

    @property
    def label(self) -> str | None:
        return f"{self.x_label}/{self.y_label}" if self.x_label and self.y_label else None


@dataclass(frozen=True)
class ColumnPlanLevels:
    """A column plan and the numbers of its title range (None: a name without number)."""

    drawing_id: str
    formal_number: str
    view_key: str
    title: str
    title_handles: tuple[str, ...]
    frame_id: str | None
    zone_ids: tuple[str, ...]
    lower_m: float | None
    upper_m: float | None


@dataclass(frozen=True)
class FloorView:
    """A titled plan (slab, beam, ...) whose title already gives its level a number."""

    drawing_id: str
    formal_number: str
    view_key: str
    view_type: str
    title: str
    value_m: float
    zone_ids: tuple[str, ...]


@dataclass(frozen=True)
class MentionUnit:
    """What one answer is applied to: a schedule row end or a block of a titled view."""

    item_id: str
    kind: str
    drawing_id: str
    formal_number: str
    view_key: str
    handles: tuple[str, ...]
    written: str
    mark_key: str | None = None
    mark: str | None = None
    other_end_m: float | None = None
    zone_id: str | None = None

    @property
    def subject_ref(self) -> str:
        return _cad(self.drawing_id, self.handles[0])


@dataclass(frozen=True)
class NameMention:
    """One question: an unresolved level name (schedule rows of one frame, or one view title end)."""

    name: str
    name_key: str
    frame_id: str
    kind: str
    end: str
    units: tuple[MentionUnit, ...]
    drawing_id: str | None = None
    formal_number: str | None = None
    view_key: str | None = None
    title: str | None = None
    other_end_m: float | None = None
    exact_name_values: tuple[float, ...] = ()
    view_type: str | None = None


@dataclass(frozen=True)
class LevelAliasInputs:
    """Everything A1 reads. ``level_alias_inputs`` builds it from the skeleton; tests and
    other sources (the evidence index) may build it directly."""

    frames: tuple[AxisFrame, ...]
    zones: tuple[ZoneLabels, ...]
    levels: tuple[LevelOption, ...]
    mentions: tuple[NameMention, ...]
    placements: tuple[MarkPlacement, ...]
    column_plans: tuple[ColumnPlanLevels, ...]
    sheet_statements: tuple[LevelSaid, ...] = ()
    floor_views: tuple[FloorView, ...] = ()
    fingerprint: str | None = None
    source: str = "skeleton"


def level_alias_inputs(port: Any = None, *, skeleton: Any = None) -> LevelAliasInputs:
    """A1 inputs from the project skeleton (K1) and the column readers. Pure: reads sheets
    through ``port`` (and builds the skeleton when none is given), writes nothing."""

    from .column_plan import read_column_plan
    from .column_schedule import read_column_schedule
    from .entities import load_sheet
    from .subviews import split_sheet

    if skeleton is None:
        if port is None:
            raise ValueError("level_alias_inputs needs a port or a skeleton")
        from .skeleton import build_skeleton

        skeleton = build_skeleton(port)
    frames = tuple(_frame_axes(frame, skeleton) for frame in skeleton.frames)
    frame_by_id = {frame.frame_id: frame for frame in frames}
    zones = tuple(
        ZoneLabels(zone.zone_id, zone.frame_id, _label_pair(zone.x_range), _label_pair(zone.y_range))
        for zone in skeleton.zones
    )
    options: list[LevelOption] = []
    statements: list[LevelSaid] = []
    exact: dict[tuple[str, str], set[float]] = {}
    unresolved: set[tuple[str, str]] = set()
    for level in skeleton.levels:
        if level.frame_id is None:
            continue
        said = tuple(_said(source) for source in level.sources if source.status == "stated")
        statements.extend(
            item for item in said
            if item.source_kind in {"slab_note", "beam_note"} and item.scope_kind == "axis_range" and item.value_m is not None
        )
        if level.value_m is None:
            if level.status == "unresolved":
                unresolved.update((level.frame_id, key) for key in level.name_keys if key)
            continue
        if level.nature == STRUCTURAL:
            for key in level.name_keys:
                if key:
                    exact.setdefault((level.frame_id, key), set()).add(round(level.value_m, 4))
        options.append(LevelOption(
            level_id=level.level_id,
            frame_id=level.frame_id,
            value_m=level.value_m,
            names=tuple(level.names),
            nature=level.nature,
            role=level.role,
            zone_ids=tuple(level.zone_ids),
            value_range_m=level.value_range_m,
            said=said,
            zone_status=getattr(level, "zone_status", None),
        ))

    sheets: dict[str, Any] = {}
    views: dict[tuple[str, str], Any] = {}

    def view_of(drawing_id: str, view_key: str) -> Any:
        if drawing_id not in sheets:
            sheets[drawing_id] = load_sheet(port, drawing_id) if port is not None else None
            if sheets[drawing_id] is not None:
                for view in split_sheet(sheets[drawing_id]).views:
                    views[(drawing_id, view.key)] = view
        return views.get((drawing_id, view_key))

    floor_views: list[FloorView] = []
    for registration in skeleton.registrations:
        ends = registration.level.ends
        if registration.frame_id is None or not registration.view_type or registration.view_type in _COLUMN_VIEW_TYPES:
            continue
        if len(ends) != 1 or ends[0].end != "at" or ends[0].value_m is None:
            continue
        floor_views.append(FloorView(
            drawing_id=registration.drawing_id,
            formal_number=registration.formal_number,
            view_key=registration.view_key,
            view_type=registration.view_type,
            title=registration.title or "",
            value_m=ends[0].value_m,
            zone_ids=tuple(registration.zone_ids) or (f"zone:{registration.frame_id}",),
        ))

    column_plans: list[ColumnPlanLevels] = []
    placements: list[MarkPlacement] = []
    for registration in skeleton.registrations:
        if registration.view_type != "column_plan":
            continue
        ends = {end.end: end for end in registration.level.ends}
        column_plans.append(ColumnPlanLevels(
            drawing_id=registration.drawing_id,
            formal_number=registration.formal_number,
            view_key=registration.view_key,
            title=registration.title or "",
            title_handles=tuple(registration.level.title_handles),
            frame_id=registration.frame_id,
            zone_ids=tuple(registration.zone_ids),
            lower_m=ends["lower"].value_m if "lower" in ends else None,
            upper_m=ends["upper"].value_m if "upper" in ends else None,
        ))
        view = view_of(registration.drawing_id, registration.view_key)
        if view is None:
            continue
        reading = read_column_plan(view, unit=registration.unit, port=port)
        for instance in reading.instances:
            if not instance.mark.key or not instance.mark.bound:
                continue
            placements.append(_placement(instance, registration, skeleton, frame_by_id))

    schedule_frames = {(entry.drawing_id, entry.view_key): entry.frame_id for entry in skeleton.schedules}
    rows_by_name: dict[tuple[str, str, str], list[MentionUnit]] = {}
    names_written: dict[tuple[str, str, str], str] = {}
    for registration in skeleton.registrations:
        if registration.view_type != "column_schedule":
            continue
        frame_id = schedule_frames.get((registration.drawing_id, registration.view_key))
        view = view_of(registration.drawing_id, registration.view_key)
        if frame_id is None or view is None:
            continue
        for row in read_column_schedule(view).rows:
            level_range, text = row.elevation, row.elevation_text
            if level_range is None or text is None or not row.mark_key:
                continue
            for end_name, end, other in (("lower", level_range.lower, level_range.upper), ("upper", level_range.upper, level_range.lower)):
                key = level_name_key(end.name)
                if not end.name or end.value_m is not None or (frame_id, key) not in unresolved:
                    continue
                unit = MentionUnit(
                    item_id=f"row:{row.drawing_id}:{text.handle}:{end_name}",
                    kind=UNIT_SCHEDULE_ROW,
                    drawing_id=row.drawing_id,
                    formal_number=row.formal_number,
                    view_key=row.view_key,
                    handles=(text.handle,),
                    written=text.value,
                    mark_key=row.mark_key,
                    mark=row.mark,
                    other_end_m=other.value_m,
                )
                rows_by_name.setdefault((frame_id, key, end_name), []).append(unit)
                names_written.setdefault((frame_id, key, end_name), end.name)

    mentions: list[NameMention] = []
    for (frame_id, key, end_name), units in rows_by_name.items():
        mentions.append(NameMention(
            name=names_written[(frame_id, key, end_name)],
            name_key=key,
            frame_id=frame_id,
            kind=MENTION_SCHEDULE,
            end=end_name,
            units=tuple(units),
            exact_name_values=tuple(sorted(exact.get((frame_id, key), ()))),
        ))
    for registration in skeleton.registrations:
        if registration.frame_id is None or not registration.level.title_handles:
            continue
        ends = registration.level.ends
        for end in ends:
            key = level_name_key(end.name)
            if end.status != "unresolved" or not end.name or (registration.frame_id, key) not in unresolved:
                continue
            others = [other.value_m for other in ends if other is not end and other.value_m is not None]
            zone_ids = tuple(registration.zone_ids) or (f"zone:{registration.frame_id}",)
            handles = tuple(registration.level.title_handles)
            units = tuple(
                MentionUnit(
                    item_id=f"title:{registration.drawing_id}:{handles[0]}:{end.end}:{zone_id}",
                    kind=UNIT_TITLE_BLOCK,
                    drawing_id=registration.drawing_id,
                    formal_number=registration.formal_number,
                    view_key=registration.view_key,
                    handles=handles,
                    written=registration.title or end.written,
                    other_end_m=others[0] if others else None,
                    zone_id=zone_id,
                )
                for zone_id in zone_ids
            )
            mentions.append(NameMention(
                name=end.name,
                name_key=key,
                frame_id=registration.frame_id,
                kind=MENTION_TITLE,
                end=end.end,
                units=units,
                drawing_id=registration.drawing_id,
                formal_number=registration.formal_number,
                view_key=registration.view_key,
                title=registration.title,
                other_end_m=others[0] if others else None,
                exact_name_values=tuple(sorted(exact.get((registration.frame_id, key), ()))),
                view_type=registration.view_type,
            ))
    return LevelAliasInputs(
        frames=frames,
        zones=zones,
        levels=tuple(options),
        mentions=tuple(mentions),
        placements=tuple(placements),
        column_plans=tuple(column_plans),
        sheet_statements=tuple(dict.fromkeys(statements)),
        floor_views=tuple(floor_views),
        fingerprint=getattr(skeleton, "fingerprint", None),
        source=f"skeleton:{getattr(skeleton, 'skeleton_version', '?')}",
    )


def _label_pair(pair: Any) -> tuple[str, str] | None:
    if not pair or pair[0] is None or pair[1] is None:
        return None
    return str(pair[0]), str(pair[1])


def _frame_axes(frame: Any, skeleton: Any) -> AxisFrame:
    x_axes = [axis for axis in sorted(frame.axes_x, key=lambda axis: axis.coord_mm) if axis.label]
    y_axes = [axis for axis in sorted(frame.axes_y, key=lambda axis: axis.coord_mm) if axis.label]
    x = tuple(axis.label for axis in x_axes)
    y = tuple(axis.label for axis in y_axes)
    coords = (tuple(float(axis.coord_mm) for axis in x_axes), tuple(float(axis.coord_mm) for axis in y_axes))
    if frame.frame_id == "main":
        name = "主楼轴网"
    else:
        numbers = sorted({
            registration.formal_number for registration in skeleton.registrations
            if registration.frame_id == frame.frame_id
        })
        name = f"{'、'.join(numbers)} 自成一套(无轴号)" if numbers else "无轴号视图"
    return AxisFrame(frame.frame_id, name, x, y, *coords)


def _said(source: Any) -> LevelSaid:
    return LevelSaid(
        drawing_id=source.drawing_id,
        formal_number=source.formal_number,
        view_key=source.view_key,
        source_kind=source.source_kind,
        text=source.text,
        handles=tuple(source.handles),
        value_m=source.value_m,
        nature=source.nature,
        scope_kind=source.scope_kind,
        zone_ids=tuple(source.zone_ids),
    )


def _placement(instance: Any, registration: Any, skeleton: Any, frames: Mapping[str, AxisFrame]) -> MarkPlacement:
    x_label = y_label = None
    x_mm = y_mm = None
    frame_id = registration.frame_id
    point = skeleton.to_frame(registration.drawing_id, registration.view_key, *instance.center)
    if point is not None and point.frame_id in frames and (frames[point.frame_id].x_labels or frames[point.frame_id].y_labels):
        grid = skeleton.grid_ref(point.frame_id, point.x_mm, point.y_mm)
        frame_id, x_label, y_label = point.frame_id, grid.x_label, grid.y_label
        x_mm, y_mm = float(point.x_mm), float(point.y_mm)
    else:
        x_axis, y_axis = instance.grid.x_axis, instance.grid.y_axis
        x_label = x_axis.label if x_axis is not None else None
        y_label = y_axis.label if y_axis is not None else None
    return MarkPlacement(
        mark_key=instance.mark.key,
        mark=instance.mark.raw or instance.mark.key,
        drawing_id=registration.drawing_id,
        formal_number=registration.formal_number,
        view_key=registration.view_key,
        frame_id=frame_id,
        x_label=x_label,
        y_label=y_label,
        x_mm=x_mm,
        y_mm=y_mm,
    )


# --------------------------------------------------------------------------- A1 task


LEVEL_ALIAS_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["answers"],
    "properties": {
        "answers": {
            "type": "array",
            "maxItems": 64,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["mention_id", "decision", "bindings", "candidates"],
                "properties": {
                    "mention_id": {"type": "string", "maxLength": 16},
                    "note": {"type": "string", "maxLength": 120},
                    "decision": {"type": "string", "enum": [DECISION_BIND, DECISION_NOT_STATED, DECISION_SEVERAL, DECISION_NO_MATCH]},
                    "bindings": {
                        "type": "array",
                        "maxItems": 6,
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["level_id", "axis_from", "axis_to"],
                            "properties": {
                                "level_id": {"type": "string", "maxLength": 16},
                                "axis_from": {"type": ["string", "null"], "maxLength": 8},
                                "axis_to": {"type": ["string", "null"], "maxLength": 8},
                            },
                        },
                    },
                    "candidates": {"type": "array", "maxItems": 8, "items": {"type": "string", "maxLength": 16}},
                },
            },
        }
    },
}

LEVEL_ALIAS_INSTRUCTIONS = (
    "你在核对一套结构施工图里只写了名称、没写数字的标高。levels 是全项目的标高表（封闭选项）：每行有 id、所属轴网 frame、"
    "数值 value、名称 names、性质 nature、用途 role、所在分区 zones 和写出这个数的原文 said。mentions 是规则定不了数值的名称："
    "柱表标高段一端写的名称（rows 按图号和原文分组，columns 给出每个柱号在柱平面图上的轴线位置 at 和它出现在哪些柱平面图 plans 上），"
    "或图名里的名称（drawn 是该图画出的轴线范围，sheet_notes 是同一张图说明里写的标高）。column_plans 是全部柱平面图及其图名。"
    "对每个 mention 判断这个名称指标高表里的哪一行。只根据名称与原文的对应、柱号所在的柱平面图和图上位置判断，不要按层高、比例或常识推算数值。"
)

LEVEL_ALIAS_RULES = (
    "每个 mention 给且只给一条回答，mention_id 取自 mentions。",
    "decision 为 bind 时，bindings 给出 level_id（只能取 levels 里的 id，frame 必须与 mention 相同）。同一个名称在不同轴线范围对应不同的行时"
    "（例如两处楼梯间高度不同），每个范围给一条 binding，用 axis_from、axis_to 写出该范围两端的轴号（同一方向，取自该行 zones 里的轴号）；"
    "全部位置都对应同一行时 axis_from、axis_to 填 null。同一轴线范围内不要给两个不同的行。",
    "柱表里的名称是柱段的上端或下端：所选的行必须与该柱号所在柱平面图图名里同一端的标高一致，且该柱号不出现在完全高于（上端）或完全低于（下端）这个标高的柱平面图上。"
    "图名里的名称要与该图 sheet_notes 里同一轴线范围写出的标高一致；drawn 有几块时逐块判断，各块按 sheet_notes 分别给 binding。"
    "板、梁配筋图图名里的名称指这张图画的楼层，所选的行不能已有同类配筋图（见 said 里的图名）。",
    "只选 nature 为 结构标高 的行；建筑标高、底标高不是柱段或图名的标高。zone_status 写“仅房间，位置未定”的行只在说明点名的房间里成立，"
    "不能作为名称的标高。所选行有 names 时，它的名称与 mention 的名称须是同一名称的简称或全称"
    "（如 机房屋面 是 电梯机房屋面 的简称）；所指不同的名称（如 主屋面 与 设备间屋面）不能互相归并。名称含“基础”的只选 role 为 基础 的行，"
    "含“屋面”“楼面”的和板、梁配筋图图名里的名称只选 role 为 楼面 或 屋面 的行。",
    "没有任何原文给出这个名称的数值时 decision 填 not_stated，不要用图名另一端、相邻的标高或常见做法代替；有几行都可能、定不了时填 several，并在 candidates 里列出这些行的 id；"
    "标高表里没有对应的行时填 no_match。这三种情况 bindings 填空列表；不是 several 时 candidates 填空列表。",
    "note 不超过 40 字，写判断依据。",
)

LEVEL_ALIAS_EXAMPLE = {
    "answers": [
        {
            "mention_id": "m1",
            "note": "两处的柱平面图标高不同，按轴线分开",
            "decision": DECISION_BIND,
            "bindings": [
                {"level_id": "L07", "axis_from": "C", "axis_to": "D"},
                {"level_id": "L09", "axis_from": "E", "axis_to": "F"},
            ],
            "candidates": [],
        },
        {"mention_id": "m2", "note": "没有原文写出数值", "decision": DECISION_NOT_STATED, "bindings": [], "candidates": []},
    ]
}


class LevelAliasTask(SchemaTask):
    """A1: merge a level name without number into the closed level table (design 5.1)."""

    task_id = LEVEL_ALIAS_TASK_ID
    prompt_version = LEVEL_ALIAS_PROMPT_VERSION
    answer_schema = LEVEL_ALIAS_SCHEMA
    instructions = LEVEL_ALIAS_INSTRUCTIONS
    task_label = "标高名称归并"
    rules = LEVEL_ALIAS_RULES
    rules_version = LEVEL_ALIAS_RULES_VERSION
    answer_example = LEVEL_ALIAS_EXAMPLE
    enabled_by_default = False
    thinking = THINKING

    def __init__(self, *, thinking: str = THINKING) -> None:
        self.thinking = thinking

    def expected_items(self, candidates: Any) -> Sequence[ExpectedItem]:
        context = _context(candidates, _A1)
        return tuple(
            ExpectedItem(unit.item_id, unit.subject_ref, context.fingerprints[unit.item_id])
            for mention in context.mentions.values()
            for unit in mention.units
        )

    def verify(self, answer: Mapping[str, Any], candidates: Any) -> Sequence[AssistItemResult]:
        return verify_level_alias(answer, candidates)


@dataclass(frozen=True)
class _Span:
    orientation: str
    low: int
    high: int


@dataclass(frozen=True)
class _AliasContext:
    inputs: LevelAliasInputs
    options: Mapping[str, LevelOption]
    option_alias: Mapping[str, str]
    mentions: Mapping[str, NameMention]
    frames: Mapping[str, AxisFrame]
    zones: Mapping[str, ZoneLabels]
    placements: Mapping[tuple[str, str], tuple[MarkPlacement, ...]]
    plans: Mapping[tuple[str, str], ColumnPlanLevels]
    statements: Mapping[str, tuple[LevelSaid, ...]]
    architectural: tuple[LevelSaid, ...]
    fingerprints: Mapping[str, str]
    refs: frozenset[str]


class LevelAliasJob(NamedTuple):
    task: LevelAliasTask
    candidates: AssistCandidates
    budget: AssistBudget


def build_level_alias_task(
    inputs: LevelAliasInputs | None = None,
    *,
    port: Any = None,
    thinking: str = THINKING,
) -> LevelAliasJob | None:
    """Task, candidates and budget of the project's A1 call; None when no name needs it.
    ``inputs`` defaults to ``level_alias_inputs(port)``."""

    if inputs is None:
        inputs = level_alias_inputs(port)
    candidates = level_alias_candidates(inputs)
    if candidates is None:
        return None
    task = LevelAliasTask(thinking=thinking)
    return LevelAliasJob(task, candidates, suggested_budget(task))


def suggested_budget(task: SchemaTask) -> AssistBudget:
    """One request at the task's level: the level's request cap plus the runner's margin."""

    level = getattr(task, "thinking", "off")
    cap = level_budget(level).call_timeout_s
    return AssistBudget(timeout_s=max(30.0, cap / 0.75), max_calls=1, max_concurrency=1 if level != "off" else 4)


def level_alias_candidates(inputs: LevelAliasInputs) -> AssistCandidates | None:
    """Pure: the model view (no coordinates, no handles), the alias → ref table and the
    verification context. None when there is no mention."""

    if not inputs.mentions:
        return None
    frames = {frame.frame_id: frame for frame in inputs.frames}
    zones = {zone.zone_id: zone for zone in inputs.zones}
    frame_alias = {frame.frame_id: f"F{index}" for index, frame in enumerate(inputs.frames, start=1)}
    used_frames = {mention.frame_id for mention in inputs.mentions}
    levels = sorted(
        (level for level in inputs.levels if level.frame_id in used_frames),
        key=lambda level: (level.frame_id != "main", level.frame_id, level.value_m, level.nature),
    )
    option_alias = {level.level_id: f"L{index:02d}" for index, level in enumerate(levels, start=1)}
    options = {option_alias[level.level_id]: level for level in levels}
    plans = [plan for plan in inputs.column_plans if plan.frame_id in used_frames]
    plan_alias = {(plan.drawing_id, plan.view_key): f"P{index}" for index, plan in enumerate(plans, start=1)}
    placements: dict[tuple[str, str], list[MarkPlacement]] = {}
    for placement in inputs.placements:
        if placement.frame_id is not None:
            placements.setdefault((placement.frame_id, placement.mark_key), []).append(placement)
    statements: dict[str, list[LevelSaid]] = {}
    for statement in inputs.sheet_statements:
        statements.setdefault(statement.drawing_id, []).append(statement)
    architectural = _architectural_statements(inputs)

    refs = _Refs("r")
    mention_alias: dict[str, NameMention] = {}
    view_mentions = []
    for index, mention in enumerate(_ordered_mentions(inputs.mentions), start=1):
        alias = f"m{index}"
        mention_alias[alias] = mention
        for unit in mention.units:
            for handle in unit.handles:
                refs.add(_cad(unit.drawing_id, handle))
        view_mentions.append(_mention_view(alias, mention, frame_alias, zones, placements, plan_alias, statements))
    for level in levels:
        for said in _said_shown(level):
            for handle in said.handles:
                refs.add(_cad(said.drawing_id, handle))
    for plan in plans:
        for handle in plan.title_handles:
            refs.add(_cad(plan.drawing_id, handle))
    for statement in (*inputs.sheet_statements, *architectural):
        for handle in statement.handles:
            refs.add(_cad(statement.drawing_id, handle))

    view = {
        "frames": [
            {
                "frame": frame_alias[frame.frame_id],
                "name": frame.name,
                "axes": " | ".join(" ".join(labels) for labels in (frame.x_labels, frame.y_labels) if labels),
            }
            for frame in inputs.frames if frame.frame_id in used_frames
        ],
        "levels": [_level_view(option_alias[level.level_id], level, frame_alias, zones) for level in levels],
        "column_plans": [
            {
                "id": plan_alias[(plan.drawing_id, plan.view_key)],
                "sheet": plan.formal_number,
                "title": plan.title,
                "drawn": [zones[zone_id].text() for zone_id in plan.zone_ids if zone_id in zones],
            }
            for plan in plans
        ],
        "mentions": view_mentions,
    }
    frame_inputs = {frame_id: _frame_inputs(inputs, frame_id) for frame_id in used_frames}
    fingerprints = {
        unit.item_id: _digest([
            (unit.item_id, unit.kind, unit.drawing_id, unit.view_key, unit.handles, unit.written, unit.mark_key,
             unit.other_end_m, unit.zone_id),
            (mention.name, mention.name_key, mention.frame_id, mention.kind, mention.end, mention.view_type,
             mention.title, mention.other_end_m, mention.exact_name_values),
            frame_inputs[mention.frame_id],
        ])
        for mention in mention_alias.values()
        for unit in mention.units
    }
    context = _AliasContext(
        inputs=inputs,
        options=options,
        option_alias={level_id: alias for level_id, alias in option_alias.items()},
        mentions=mention_alias,
        frames=frames,
        zones=zones,
        placements={key: tuple(value) for key, value in placements.items()},
        plans={(plan.drawing_id, plan.view_key): plan for plan in inputs.column_plans},
        statements={key: tuple(value) for key, value in statements.items()},
        architectural=architectural,
        fingerprints=fingerprints,
        refs=frozenset(refs.by_ref),
    )
    return AssistCandidates(view=view, refs=refs.table(), context={_A1: context})


def _frame_inputs(inputs: LevelAliasInputs, frame_id: str) -> str:
    """Digest of what the verdict of a unit on ``frame_id`` is checked against: the frame's
    axes and zones, its levels with what states them, its column plans and mark placements
    (rows), and the sheet notes and floor views (titles) on its zones. Staleness key of the
    unit with its mention: never the skeleton's own fingerprint, which a reader version or
    an import changes while all of these stay as they were, nor another frame's inputs."""

    zones = [zone for zone in inputs.zones if zone.frame_id == frame_id]
    own = {zone.zone_id for zone in zones}
    return _digest([
        [
            (frame.name, frame.x_labels, frame.y_labels, [_rounded(coord) for coord in frame.x_coords_mm],
             [_rounded(coord) for coord in frame.y_coords_mm])
            for frame in inputs.frames if frame.frame_id == frame_id
        ],
        [(zone.zone_id, zone.x_range, zone.y_range) for zone in zones],
        [
            (
                level.level_id, level.value_m, level.nature, level.role, level.zone_ids, level.zone_status,
                level.value_range_m, level.names,
                [
                    (said.drawing_id, said.formal_number, said.source_kind, said.text, said.handles, said.value_m,
                     said.nature, said.zone_ids)
                    for said in level.said
                ],
            )
            for level in inputs.levels if level.frame_id == frame_id
        ],
        [
            (placement.mark_key, placement.drawing_id, placement.view_key, placement.label,
             _rounded(placement.x_mm), _rounded(placement.y_mm))
            for placement in inputs.placements if placement.frame_id == frame_id
        ],
        [
            (plan.drawing_id, plan.view_key, plan.title, plan.title_handles, plan.lower_m, plan.upper_m, plan.zone_ids)
            for plan in inputs.column_plans if plan.frame_id == frame_id
        ],
        [
            (item.drawing_id, item.text, item.handles, item.value_m, item.nature, item.zone_ids)
            for item in inputs.sheet_statements if own.intersection(item.zone_ids)
        ],
        [
            (view.drawing_id, view.view_key, view.view_type, view.value_m, view.zone_ids)
            for view in inputs.floor_views if own.intersection(view.zone_ids)
        ],
    ])


def _rounded(value: float | None) -> float | None:
    return None if value is None else round(value, 1)


def _architectural_statements(inputs: LevelAliasInputs) -> tuple[LevelSaid, ...]:
    """Every place a number is written as an architectural elevation (the sources of the
    architectural levels, the architectural sheet notes), once each, with its number and the
    zones it is stated on."""

    found: dict[tuple[str, tuple[str, ...], str], LevelSaid] = {}
    for level in inputs.levels:
        for said in level.said:
            if ARCHITECTURAL not in (said.nature, level.nature):
                continue
            value = said.value_m if said.value_m is not None else level.value_m
            found.setdefault(
                (said.drawing_id, said.handles, said.text),
                replace(said, value_m=value, zone_ids=said.zone_ids or level.zone_ids),
            )
    for statement in inputs.sheet_statements:
        if statement.nature == ARCHITECTURAL and statement.value_m is not None:
            found.setdefault((statement.drawing_id, statement.handles, statement.text), statement)
    return tuple(found.values())


def _ordered_mentions(mentions: Iterable[NameMention]) -> list[NameMention]:
    return sorted(
        mentions,
        key=lambda mention: (
            mention.kind != MENTION_SCHEDULE,
            mention.frame_id != "main",
            mention.formal_number or "",
            mention.name_key,
            mention.end,
            mention.view_key or "",
        ),
    )


def _said_shown(level: LevelOption) -> list[LevelSaid]:
    seen: set[str] = set()
    shown: list[LevelSaid] = []
    for said in sorted(level.said, key=lambda item: (_SOURCE_ORDER.get(item.source_kind, 3), item.formal_number)):
        text = f"{said.formal_number}{said.text}"
        if text in seen:
            continue
        seen.add(text)
        shown.append(said)
        if len(shown) == MAX_SAID_PER_LEVEL:
            break
    return shown


def _level_view(alias: str, level: LevelOption, frame_alias: Mapping[str, str], zones: Mapping[str, ZoneLabels]) -> dict[str, Any]:
    view: dict[str, Any] = {
        "id": alias,
        "frame": frame_alias.get(level.frame_id, level.frame_id),
        "value": _value_text(level.value_m),
        "names": list(level.names),
        "nature": _NATURE_LABEL.get(level.nature, level.nature),
    }
    if level.value_range_m is not None:
        view["range"] = f"{_value_text(level.value_range_m[0])}~{_value_text(level.value_range_m[1])}"
    if level.role:
        view["role"] = _ROLE_LABEL.get(level.role, level.role)
    if level.zone_status == ROOM_ONLY:
        view["zones"] = []
        view["zone_status"] = NOTE_ROOM_ONLY
    else:
        view["zones"] = [zones[zone_id].text() for zone_id in level.zone_ids if zone_id in zones]
    view["said"] = [
        f"{said.formal_number} {_SOURCE_LABEL.get(said.source_kind, said.source_kind)}: {said.text}"
        for said in _said_shown(level)
    ]
    return view


def _mention_view(
    alias: str,
    mention: NameMention,
    frame_alias: Mapping[str, str],
    zones: Mapping[str, ZoneLabels],
    placements: Mapping[tuple[str, str], list[MarkPlacement]],
    plan_alias: Mapping[tuple[str, str], str],
    statements: Mapping[str, list[LevelSaid]],
) -> dict[str, Any]:
    view: dict[str, Any] = {
        "id": alias,
        "frame": frame_alias.get(mention.frame_id, mention.frame_id),
        "name": mention.name,
        "where": _END_LABEL.get((mention.kind, mention.end), mention.end),
    }
    if mention.kind == MENTION_SCHEDULE:
        groups: dict[tuple[str, str], list[MentionUnit]] = {}
        for unit in mention.units:
            groups.setdefault((unit.formal_number, unit.written), []).append(unit)
        view["rows"] = [
            {
                "sheet": sheet,
                "written": written,
                "columns": [_column_view(unit, mention.frame_id, placements, plan_alias) for unit in units],
            }
            for (sheet, written), units in sorted(groups.items())
        ]
        return view
    view["sheet"] = mention.formal_number
    view["title"] = mention.title
    view["drawn"] = [zones[unit.zone_id].text() for unit in mention.units if unit.zone_id in zones]
    notes = [statement.text for statement in statements.get(mention.drawing_id or "", ())]
    if notes:
        view["sheet_notes"] = list(dict.fromkeys(notes))
    return view


def _column_view(
    unit: MentionUnit,
    frame_id: str,
    placements: Mapping[tuple[str, str], list[MarkPlacement]],
    plan_alias: Mapping[tuple[str, str], str],
) -> dict[str, Any]:
    found = placements.get((frame_id, unit.mark_key or ""), [])
    labels = list(dict.fromkeys(placement.label for placement in found if placement.label))
    shown = labels[:MAX_POSITIONS_SHOWN]
    if len(labels) > len(shown):
        shown.append(f"…共{len(labels)}处")
    plans = sorted(
        {plan_alias[(placement.drawing_id, placement.view_key)] for placement in found if (placement.drawing_id, placement.view_key) in plan_alias},
        key=lambda alias: int(alias[1:]),
    )
    return {"mark": unit.mark or unit.mark_key, "at": " ".join(shown) or "柱平面图上未找到", "plans": " ".join(plans)}


def _context(candidates: Any, key: str) -> Any:
    if not isinstance(candidates, AssistCandidates) or key not in candidates.context:
        raise TypeError(f"candidates were not built by this module ({key})")
    return candidates.context[key]


@dataclass(frozen=True)
class _Binding:
    index: int
    alias: str
    option: LevelOption | None
    span: _Span | None
    reason: str | None
    checks: tuple[str, ...]
    scope_text: str | None
    claim: bool
    axis_labels: tuple[str, str] | None = None


def verify_level_alias(answer: Mapping[str, Any], candidates: Any) -> list[AssistItemResult]:
    """A1 business checks (module docstring); one result per unit of every answered mention."""

    context: _AliasContext = _context(candidates, _A1)
    entries = answer.get("answers") if isinstance(answer, Mapping) else None
    entries = entries if isinstance(entries, list) else []
    duplicated = find_duplicates(entry.get("mention_id") for entry in entries if isinstance(entry, Mapping))
    results: list[AssistItemResult] = []
    done: set[str] = set()
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        alias = str(entry.get("mention_id"))
        mention = context.mentions.get(alias)
        if mention is None:
            results.append(AssistItemResult.dropped(f"{STRAY_PREFIX}{alias}", ReasonCode.UNKNOWN_ID))
            continue
        if alias in done:
            continue
        done.add(alias)
        if alias in duplicated:
            results.extend(_unit_dropped(context, unit, ReasonCode.DUPLICATE_ID) for unit in mention.units)
            continue
        results.extend(_judge_mention(context, mention, entry))
    return results


def _unit_dropped(context: _AliasContext, unit: MentionUnit, reason: str, checks: Sequence[str] = ()) -> AssistItemResult:
    return AssistItemResult.dropped(
        unit.item_id, reason, checks=checks, subject_ref=unit.subject_ref, fingerprint=context.fingerprints[unit.item_id]
    )


def _unit_abstained(
    context: _AliasContext,
    unit: MentionUnit,
    reason: str,
    payload: Mapping[str, Any] | None = None,
    evidence_refs: Iterable[str] = (),
    checks: Sequence[str] = (CheckName.CLOSED_OPTION,),
) -> AssistItemResult:
    if payload:
        return AssistItemResult(
            unit.item_id, ItemState.ABSTAINED, payload, tuple(_allowed(context, evidence_refs)), tuple(checks), reason,
            unit.subject_ref, context.fingerprints[unit.item_id],
        )
    return AssistItemResult.abstained(
        unit.item_id, reason, subject_ref=unit.subject_ref, fingerprint=context.fingerprints[unit.item_id]
    )


def _judge_mention(context: _AliasContext, mention: NameMention, entry: Mapping[str, Any]) -> list[AssistItemResult]:
    decision = entry.get("decision")
    if decision == DECISION_NOT_STATED:
        return [_unit_abstained(context, unit, NOT_STATED) for unit in mention.units]
    if decision == DECISION_NO_MATCH:
        return [_unit_abstained(context, unit, NO_MATCHING_LEVEL) for unit in mention.units]
    if decision == DECISION_SEVERAL:
        named = [context.options.get(str(alias)) for alias in entry.get("candidates") or ()]
        valid = [option for option in named if option is not None and option.frame_id == mention.frame_id]
        payload = {
            "candidates": list(dict.fromkeys(option.level_id for option in valid)),
            "values_m": list(dict.fromkeys(option.value_m for option in valid)),
        } if valid else None
        return [_unit_abstained(context, unit, SEVERAL_CANDIDATES, payload) for unit in mention.units]
    raw = entry.get("bindings") or []
    if decision != DECISION_BIND or not raw:
        return [_unit_dropped(context, unit, ReasonCode.VALUE_MISSING) for unit in mention.units]
    bindings = [_check_binding(context, mention, index, item) for index, item in enumerate(raw)]
    # A failed binding that still names a level over a known range is a claim as well:
    # two different levels claimed for one range block each other.
    conflicting = _conflicts([binding for binding in bindings if binding.claim])
    usable = [binding for binding in bindings if binding.reason is None and binding.index not in conflicting]
    blocked = [binding for binding in bindings if binding.index in conflicting]
    invalid = [binding for binding in bindings if binding.reason is not None and binding.index not in conflicting]
    judge = _judge_row if mention.kind == MENTION_SCHEDULE else _judge_block
    return [judge(context, mention, unit, usable, blocked, invalid) for unit in mention.units]


def _check_binding(context: _AliasContext, mention: NameMention, index: int, item: Any) -> _Binding:
    item = item if isinstance(item, Mapping) else {}
    alias = str(item.get("level_id"))
    checks = Checks(alias)
    option = context.options.get(alias)
    frame = context.frames.get(mention.frame_id)
    first, last = item.get("axis_from"), item.get("axis_to")
    scoped = first is not None or last is not None
    located = [frame.locate(str(label)) if frame is not None and label is not None else None for label in (first, last)]
    span: _Span | None = None
    scope_text: str | None = None
    if all(located) and located[0][0] == located[1][0]:
        low, high = sorted((located[0][1], located[1][1]))
        span = _Span(located[0][0], low, high)
        scope_text = f"{first}-{last}"
    if checks.run(CheckName.CLOSED_OPTION, None if option is not None else ReasonCode.OPTION_NOT_IN_CLOSED_SET):
        checks.run("frame", None if option.frame_id == mention.frame_id else FRAME_MISMATCH)
        checks.run("nature", None if option.nature == STRUCTURAL else NATURE_MISMATCH)
        checks.run("level_name", None if _names_compatible(mention.name_key, option.names) else NAME_DIFFERS)
        roles = _expected_roles(mention)
        if roles is not None:
            checks.run("level_role", None if option.role in roles else ROLE_MISMATCH)
    if checks.ok and scoped:
        checks.run("axis_range_complete", None if first is not None and last is not None else AXIS_RANGE_INCOMPLETE)
        checks.run(CheckName.AXIS_LABEL, None if all(located) else AXIS_NOT_IN_FRAME)
        checks.run("axis_orientation", None if span is not None else AXIS_ORIENTATION_MIXED)
        if checks.ok:
            inside = any(_span_within_zone(span, context.zones.get(zone_id), frame) for zone_id in option.zone_ids)
            checks.run("level_zone", None if inside else AXIS_OUTSIDE_LEVEL_ZONE)
    if checks.ok and mention.exact_name_values:
        checks.run("r3_exact_name", None if any(_same(option.value_m, value) for value in mention.exact_name_values) else CONTRADICTS_R3)
    claim = option is not None and (span is not None or not scoped)
    labels = (str(first), str(last)) if span is not None else None
    return _Binding(index, alias, option, span, checks.reason, tuple(checks.passed), scope_text, claim, labels)


def _expected_roles(mention: NameMention) -> frozenset[str] | None:
    """Roles a level may have for this name (the skeleton's name words; a plan title names a floor)."""

    key = mention.name_key
    if "基础" in key:
        return _FOUNDATION_ROLES
    if "屋面" in key or key.endswith(("楼面", "地面", "地坪")):
        return _FLOOR_ROLES
    if mention.kind == MENTION_TITLE and mention.end == "at":
        return _FLOOR_ROLES
    return None


def _names_compatible(name_key: str, names: Sequence[str]) -> bool:
    """A level the drawings name takes another name only as its abbreviation or expansion.

    ``楼梯屋面`` / ``楼电梯屋面`` and ``屋面`` / ``主屋面`` are compatible (one is a subsequence of
    the other); ``楼梯屋面`` / ``主屋面`` are not.
    """

    keys = [level_name_key(name) for name in names if name]
    return not keys or any(_subsequence(name_key, key) or _subsequence(key, name_key) for key in keys)


def _subsequence(short: str, long: str) -> bool:
    position = 0
    for char in long:
        if position < len(short) and short[position] == char:
            position += 1
    return bool(short) and position == len(short)


def _zone_span(zone: ZoneLabels | None, frame: AxisFrame | None, orientation: str) -> tuple[int, int] | None:
    if zone is None or frame is None:
        return None
    pair = zone.x_range if orientation == "x" else zone.y_range
    labels = frame.x_labels if orientation == "x" else frame.y_labels
    if pair is None or pair[0] not in labels or pair[1] not in labels:
        return None
    return tuple(sorted((labels.index(pair[0]), labels.index(pair[1]))))  # type: ignore[return-value]


def _conflicts(bindings: Sequence[_Binding]) -> set[int]:
    found: set[int] = set()
    for position, first in enumerate(bindings):
        for second in bindings[position + 1:]:
            if first.option.level_id == second.option.level_id:
                continue
            if _spans_overlap(first.span, second.span):
                found.update((first.index, second.index))
    return found


def _spans_overlap(first: _Span | None, second: _Span | None) -> bool:
    if first is None or second is None or first.orientation != second.orientation:
        return True
    return first.low <= second.high and second.low <= first.high


def _covers_label(span: _Span | None, frame: AxisFrame | None, placement: MarkPlacement) -> bool:
    """The column stands within the span: its centre lies between the span's end axes (an
    eccentric column up to ``ON_AXIS_TOL_MM`` beyond an end axis stands on it). Without
    coordinates (an unregistered view) its nearest axis label decides."""

    if span is None:
        return True
    if frame is None:
        return False
    coord = placement.x_mm if span.orientation == "x" else placement.y_mm
    low, high = frame.coord(span.orientation, span.low), frame.coord(span.orientation, span.high)
    if coord is not None and low is not None and high is not None:
        return min(low, high) - ON_AXIS_TOL_MM <= coord <= max(low, high) + ON_AXIS_TOL_MM
    label = placement.x_label if span.orientation == "x" else placement.y_label
    labels = frame.x_labels if span.orientation == "x" else frame.y_labels
    return label in labels and span.low <= labels.index(label) <= span.high


def _placement_in_zone(placement: MarkPlacement, zone: ZoneLabels | None, frame: AxisFrame | None) -> bool:
    if zone is None or frame is None or placement.frame_id != zone.frame_id:
        return False
    for orientation, pair in (("x", zone.x_range), ("y", zone.y_range)):
        if pair is None:
            continue
        found = _zone_span(zone, frame, orientation)
        if found is None or not _covers_label(_Span(orientation, *found), frame, placement):
            return False
    return True


def _covers_zone(span: _Span | None, zone: ZoneLabels | None, frame: AxisFrame | None) -> bool:
    if span is None:
        return True
    found = _zone_span(zone, frame, span.orientation)
    return found is not None and span.low <= found[0] and found[1] <= span.high


def _judge_row(
    context: _AliasContext,
    mention: NameMention,
    unit: MentionUnit,
    usable: Sequence[_Binding],
    blocked: Sequence[_Binding],
    invalid: Sequence[_Binding],
) -> AssistItemResult:
    frame = context.frames.get(mention.frame_id)
    placements = context.placements.get((mention.frame_id, unit.mark_key or ""), ())
    if not placements:
        return _unplaced(context, unit, MARK_NOT_ON_PLANS, usable)
    if any(_covers_label(binding.span, frame, placement) for binding in blocked for placement in placements):
        return _unit_dropped(context, unit, ReasonCode.CONFLICT)
    chosen: dict[str, _Binding] = {}
    for placement in placements:
        covering = [binding for binding in usable if _covers_label(binding.span, frame, placement)]
        if not covering:
            failing = [binding for binding in invalid if binding.span is None or _covers_label(binding.span, frame, placement)]
            if failing:
                return _unit_dropped(context, unit, failing[0].reason, failing[0].checks)
            return _unplaced(context, unit, OUTSIDE_BINDING_SCOPE, usable)
        for binding in covering:
            chosen.setdefault(binding.option.level_id, binding)
    if len(chosen) > 1:
        return _unplaced(context, unit, SPLIT_ACROSS_BINDINGS, list(chosen.values()))
    binding = next(iter(chosen.values()))
    option = binding.option
    checks = Checks(unit.item_id)
    for name in binding.checks:
        checks.passed.append(name)
    value = option.value_m
    other = unit.other_end_m
    if other is not None:
        ordered = value > other + LEVEL_TOL_M if mention.end == "upper" else value < other - LEVEL_TOL_M
        checks.run("range_order", None if ordered else BREAKS_RANGE_ORDER)
    level_views: list[ColumnPlanLevels] = []
    beyond_views: list[ColumnPlanLevels] = []
    for placement in placements:
        plan = context.plans.get((placement.drawing_id, placement.view_key))
        if plan is None:
            continue
        own = plan.upper_m if mention.end == "upper" else plan.lower_m
        if _same(own, value):
            level_views.append(plan)
        if mention.end == "upper":
            beyond = plan.lower_m is not None and plan.lower_m >= value - LEVEL_TOL_M
        else:
            beyond = plan.upper_m is not None and plan.upper_m <= value + LEVEL_TOL_M
        if beyond:
            beyond_views.append(plan)
    checks.run("plan_level_view", None if level_views else MARK_NOT_ON_LEVEL_VIEW)
    checks.run("plan_not_beyond", None if not beyond_views else MARK_CONTINUES_BEYOND)
    level_views = list({(plan.drawing_id, plan.view_key): plan for plan in level_views}.values())
    kind_said = _architectural_at(
        context, option, lambda zone: any(_placement_in_zone(placement, zone, frame) for placement in placements)
    )
    evidence = [_cad(unit.drawing_id, handle) for handle in unit.handles]
    evidence += _option_refs(context, option)
    evidence += [_cad(plan.drawing_id, handle) for plan in level_views for handle in plan.title_handles]
    evidence += [_cad(said.drawing_id, handle) for said in kind_said for handle in said.handles]
    payload = _unit_payload(mention, unit, option, binding, kind_said)
    payload.update({
        "mark": unit.mark,
        "mark_key": unit.mark_key,
        "grid_labels": sorted({placement.label for placement in placements if placement.label}),
        "plan_check": {
            "level_views": [f"{plan.formal_number} {plan.title}" for plan in level_views],
            "views_beyond": [f"{plan.formal_number} {plan.title}" for plan in beyond_views],
        },
    })
    if checks.ok and option.zone_status == ROOM_ONLY:
        return _unit_abstained(
            context, unit, ROOM_ONLY_LEVEL, _candidate_payload(payload, option, NOTE_ROOM_ONLY), evidence, checks.passed
        )
    return checks.result(
        payload=payload,
        evidence_refs=_allowed(context, evidence),
        subject_ref=unit.subject_ref,
        fingerprint=context.fingerprints[unit.item_id],
        flags=[FLAG_ARCHITECTURAL] if kind_said else [],
    )


def _unplaced(context: _AliasContext, unit: MentionUnit, reason: str, bindings: Sequence[_Binding]) -> AssistItemResult:
    """A row whose column falls in no single binding keeps the levels bound for its name as
    candidates (cross-sheet 乙1: KZ-15 and KZ-36 stay candidates). A room-only level is
    listed by its own check only, with its own note."""

    options = [
        option for option in {binding.option.level_id: binding.option for binding in bindings}.values()
        if option.zone_status != ROOM_ONLY
    ]
    if not options:
        return _unit_abstained(context, unit, reason)
    payload = {
        "candidates": [option.level_id for option in options],
        "values_m": [option.value_m for option in options],
        "note": _UNPLACED_NOTE[reason],
    }
    evidence = [_cad(unit.drawing_id, handle) for handle in unit.handles]
    evidence += [ref for option in options for ref in _option_refs(context, option)]
    return _unit_abstained(context, unit, reason, payload, evidence)


def _judge_block(
    context: _AliasContext,
    mention: NameMention,
    unit: MentionUnit,
    usable: Sequence[_Binding],
    blocked: Sequence[_Binding],
    invalid: Sequence[_Binding],
) -> AssistItemResult:
    frame = context.frames.get(mention.frame_id)
    zone = context.zones.get(unit.zone_id or "")
    if any(_spans_meet_zone(binding.span, zone, frame) for binding in blocked):
        return _unit_dropped(context, unit, ReasonCode.CONFLICT)
    covering = [binding for binding in usable if _covers_zone(binding.span, zone, frame)]
    if not covering:
        failing = [binding for binding in invalid if binding.span is None or _spans_meet_zone(binding.span, zone, frame)]
        if failing:
            return _unit_dropped(context, unit, failing[0].reason, failing[0].checks)
        return _unit_abstained(context, unit, OUTSIDE_BINDING_SCOPE)
    # Two usable bindings with different levels never both cover a zone: they would conflict.
    binding = covering[0]
    option = binding.option
    checks = Checks(unit.item_id)
    for name in binding.checks:
        checks.passed.append(name)
    inside = zone is not None and any(
        _zone_within(zone, context.zones.get(zone_id), frame) for zone_id in option.zone_ids
    )
    checks.run("level_zone", None if inside else ZONE_MISMATCH)
    other = unit.other_end_m
    if other is not None and mention.end in ("upper", "lower"):
        ordered = option.value_m > other + LEVEL_TOL_M if mention.end == "upper" else option.value_m < other - LEVEL_TOL_M
        checks.run("range_order", None if ordered else BREAKS_RANGE_ORDER)
    notes = [
        statement for statement in context.statements.get(unit.drawing_id, ())
        if any(_zones_meet(zone, context.zones.get(zone_id), frame) for zone_id in statement.zone_ids)
    ]
    agree = all(_same(statement.value_m, option.value_m) for statement in notes)
    checks.run("sheet_notes", None if agree else CONTRADICTS_SHEET_NOTE)
    own_views: list[FloorView] = []
    if mention.end == "at" and mention.view_type:
        # A level drawn by another plan of the same kind over the same zone has its own
        # drawing: this title names another floor.
        own_views = [
            view for view in context.inputs.floor_views
            if view.view_type == mention.view_type
            and _same(view.value_m, option.value_m)
            and (view.drawing_id, view.view_key) != (unit.drawing_id, unit.view_key)
            and any(_zones_meet(zone, context.zones.get(zone_id), frame) for zone_id in view.zone_ids)
        ]
        checks.run("level_view_free", None if not own_views else LEVEL_HAS_OWN_VIEW)
    kind_said = _architectural_at(context, option, lambda other: _zones_meet(zone, other, frame))
    evidence = [_cad(unit.drawing_id, handle) for handle in unit.handles]
    evidence += _option_refs(context, option)
    evidence += [_cad(statement.drawing_id, handle) for statement in notes for handle in statement.handles]
    evidence += [_cad(said.drawing_id, handle) for said in kind_said for handle in said.handles]
    payload = _unit_payload(mention, unit, option, binding, kind_said)
    payload.update({
        "zone_id": unit.zone_id,
        "zone": zone.text() if zone is not None else None,
        "sheet_notes": [statement.text for statement in notes],
    })
    if checks.ok and kind_said:
        # A title's level is the level the view itself is drawn at (slab top, beam top): a
        # number stated as architectural is never taken for it, only listed (cross-sheet 乙2,
        # decision 4).
        return _unit_abstained(
            context, unit, VALUE_KIND_MISMATCH, _candidate_payload(payload, option, _kind_note(option, kind_said)),
            evidence, checks.passed,
        )
    if checks.ok and option.zone_status == ROOM_ONLY:
        return _unit_abstained(
            context, unit, ROOM_ONLY_LEVEL, _candidate_payload(payload, option, NOTE_ROOM_ONLY), evidence, checks.passed
        )
    return checks.result(
        payload=payload,
        evidence_refs=_allowed(context, evidence),
        subject_ref=unit.subject_ref,
        fingerprint=context.fingerprints[unit.item_id],
    )


def _spans_meet_zone(span: _Span | None, zone: ZoneLabels | None, frame: AxisFrame | None) -> bool:
    if span is None:
        return True
    found = _zone_span(zone, frame, span.orientation)
    return found is not None and found[0] <= span.high and span.low <= found[1]


def _span_within_zone(span: _Span, zone: ZoneLabels | None, frame: AxisFrame | None) -> bool:
    found = _zone_span(zone, frame, span.orientation)
    return found is not None and found[0] <= span.low and span.high <= found[1]


def _zone_within(inner: ZoneLabels, outer: ZoneLabels | None, frame: AxisFrame | None) -> bool:
    """``inner`` lies in ``outer`` (same zone, or every limited orientation of ``outer`` holds it)."""

    if outer is None or inner.frame_id != outer.frame_id:
        return False
    if inner.zone_id == outer.zone_id:
        return True
    for orientation in ("x", "y"):
        if (outer.x_range if orientation == "x" else outer.y_range) is None:
            continue
        a, b = _zone_span(inner, frame, orientation), _zone_span(outer, frame, orientation)
        if a is None or b is None or not (b[0] <= a[0] and a[1] <= b[1]):
            return False
    return True


def _zones_meet(first: ZoneLabels | None, second: ZoneLabels | None, frame: AxisFrame | None) -> bool:
    if first is None or second is None or first.frame_id != second.frame_id:
        return False
    if first.zone_id == second.zone_id:
        return True
    for orientation in ("x", "y"):
        a, b = _zone_span(first, frame, orientation), _zone_span(second, frame, orientation)
        if a is None or b is None:
            continue
        if a[1] < b[0] or b[1] < a[0]:
            return False
    return True


def _option_refs(context: _AliasContext, option: LevelOption) -> list[str]:
    return [_cad(said.drawing_id, handle) for said in _said_shown(option) for handle in said.handles]


def _allowed(context: _AliasContext, refs: Iterable[str]) -> list[str]:
    return [ref for ref in dict.fromkeys(refs) if ref in context.refs]


def _architectural_at(
    context: _AliasContext, option: LevelOption, meets: Callable[[ZoneLabels], bool]
) -> list[LevelSaid]:
    """Statements writing the option's number as an architectural elevation on a zone of its
    frame that ``meets`` accepts (the column's positions, the title's zone). A statement
    without zones is never found (module docstring)."""

    found = []
    for said in context.architectural:
        if not _same(said.value_m, option.value_m):
            continue
        zones = [context.zones.get(zone_id) for zone_id in said.zone_ids]
        if any(zone is not None and zone.frame_id == option.frame_id and meets(zone) for zone in zones):
            found.append(said)
    return found


def _unit_payload(
    mention: NameMention, unit: MentionUnit, option: LevelOption, binding: _Binding, kind_said: Sequence[LevelSaid]
) -> dict[str, Any]:
    """``elevation_kind`` is decided by code: ``architectural`` when a statement writes the
    number as an architectural elevation where the unit is (``kind_statements``), else the
    nature of the bound row (``level_nature``)."""

    return {
        "unit": unit.kind,
        "drawing_id": unit.drawing_id,
        "formal_number": unit.formal_number,
        "view_key": unit.view_key,
        "handles": list(unit.handles),
        "name": mention.name,
        "name_key": mention.name_key,
        "end": mention.end,
        "written": unit.written,
        "frame_id": mention.frame_id,
        "level_id": option.level_id,
        "value_m": option.value_m,
        "value_text": _value_text(option.value_m),
        "level_nature": option.nature,
        "elevation_kind": ARCHITECTURAL if kind_said else option.nature,
        "kind_statements": [
            {"formal_number": said.formal_number, "text": said.text, "handles": list(said.handles)} for said in kind_said
        ],
        "role": option.role,
        "zone_status": option.zone_status,
        "axis_from": binding.axis_labels[0] if binding.axis_labels else None,
        "axis_to": binding.axis_labels[1] if binding.axis_labels else None,
        "binding_scope": binding.scope_text,
    }


def _candidate_payload(payload: Mapping[str, Any], option: LevelOption, note: str) -> dict[str, Any]:
    """The unit's payload with the bound level listed as a candidate only: no value to adopt."""

    found = {key: value for key, value in payload.items() if key not in ("level_id", "value_m", "value_text")}
    found.update({
        "candidates": [option.level_id],
        "values_m": [option.value_m],
        "value_texts": [_value_text(option.value_m)],
        "note": note,
    })
    return found


def _kind_note(option: LevelOption, kind_said: Sequence[LevelSaid]) -> str:
    kind = "建筑找坡标高" if any("找坡" in said.text for said in kind_said) else "建筑标高"
    places = list(dict.fromkeys(
        f"{said.formal_number} {_SOURCE_LABEL.get(said.source_kind, said.source_kind)}"
        for said in option.said if said.nature != ARCHITECTURAL
    ))[:MAX_SAID_PER_LEVEL]
    agreeing = f"数值与 {'、'.join(places)}一致，" if places else ""
    return f"{agreeing}性质为{kind}，待确认"


# --------------------------------------------------------------------------- A1 overlay


def level_alias_overlay(outcome: AssistOutcome | None, candidates: AssistCandidates) -> dict[str, Any]:
    """JSON-ready A1 result for its three readers. Every unit appears once: ``state`` is the
    item state (``not_run`` without a usable outcome), ``gap_status`` the cross-sheet gap
    vocabulary (``candidates_found`` for an abstained unit listing ``candidates``),
    ``assist_ref`` the proposal record id of an accepted unit. ``level_id`` and ``value_m``
    are set for accepted units only; a candidate unit lists ``candidates`` with a ``note``.

    Built from a live outcome. The proposal store keeps accepted items only, so a reader of
    stored proposals sees ``not_stated`` and ``candidates_found`` units as having no
    proposal; keeping abstentions is left to the background jobs."""

    context: _AliasContext = _context(candidates, _A1)
    items = {item.item_id: item for item in (outcome.items if outcome is not None else ())}
    refs: dict[str, str] = {}
    if outcome is not None and outcome.usable:
        refs = {proposal.item_id: proposal.record_id for proposal in outcome.proposals()}
    entries: list[dict[str, Any]] = []
    by_name: dict[str, dict[str, Any]] = {}
    for mention in context.mentions.values():
        summary = by_name.setdefault(f"{mention.frame_id}:{mention.name_key}", {
            "name": mention.name, "name_key": mention.name_key, "frame_id": mention.frame_id,
            "units": 0, "accepted": 0, "levels": {}, "gap_statuses": {}, "bindings": [],
        })
        for unit in mention.units:
            item = items.get(unit.item_id)
            state = str(item.state) if item is not None else GAP_NOT_RUN
            reason = item.drop_reason if item is not None else None
            payload = dict(item.payload) if item is not None else {}
            gap = _gap_status(state, reason, payload)
            entry = {
                "item_id": unit.item_id,
                "subject_ref": unit.subject_ref,
                "unit": unit.kind,
                "drawing_id": unit.drawing_id,
                "formal_number": unit.formal_number,
                "view_key": unit.view_key,
                "name": mention.name,
                "name_key": mention.name_key,
                "end": mention.end,
                "written": unit.written,
                "mark": unit.mark,
                "zone_id": unit.zone_id,
                "zone": payload.get("zone"),
                "frame_id": mention.frame_id,
                "state": state,
                "gap_status": gap,
                "reason": reason,
                "handles": list(unit.handles),
                "level_id": payload.get("level_id"),
                "value_m": payload.get("value_m"),
                "value_text": payload.get("value_text"),
                "elevation_kind": payload.get("elevation_kind"),
                "kind_statements": payload.get("kind_statements") or [],
                "flags": list(item.flags) if item is not None else [],
                "axis_from": payload.get("axis_from"),
                "axis_to": payload.get("axis_to"),
                "candidates": payload.get("candidates"),
                "note": payload.get("note"),
                "evidence_refs": list(item.evidence_refs) if item is not None else [],
                "assist_ref": refs.get(unit.item_id),
                "provenance": "llm_assisted" if state == "accepted" else None,
            }
            entries.append(entry)
            summary["units"] += 1
            summary["gap_statuses"][gap] = summary["gap_statuses"].get(gap, 0) + 1
            if state == "accepted":
                summary["accepted"] += 1
                summary["levels"][entry["level_id"]] = summary["levels"].get(entry["level_id"], 0) + 1
                _add_name_binding(summary, entry)
    return {
        "overlay_version": OVERLAY_VERSION,
        "task_id": LEVEL_ALIAS_TASK_ID,
        "prompt_version": outcome.prompt_version if outcome is not None else LEVEL_ALIAS_PROMPT_VERSION,
        "status": str(outcome.status) if outcome is not None else GAP_NOT_RUN,
        "model": (outcome.meta.get("model") if outcome is not None else None),
        "inputs_fingerprint": context.inputs.fingerprint,
        "inputs_source": context.inputs.source,
        "entries": entries,
        "by_name": by_name,
    }


def _add_name_binding(summary: dict[str, Any], entry: Mapping[str, Any]) -> None:
    """Accepted units of one name in the name-keyed shape ``{value_m, axis_from, axis_to,
    elevation_kind, handles, assist_ref}`` of a reader that has no unit to match.

    Schedule-row units of the name group by (value, axis range, kind). A title unit holds
    on its own drawing and zone only (楼梯、电梯机房屋面 is 28.250 for 9–10 on 29/33 and an
    architectural 31.600 there on 30/33), so each keeps ``drawing_id`` / ``formal_number`` /
    ``zone`` and never merges with another drawing's. A reader holding a schedule row or a
    titled view matches ``entries`` by ``subject_ref`` instead."""

    title = entry["unit"] == UNIT_TITLE_BLOCK
    place = {"drawing_id": entry["drawing_id"], "zone_id": entry["zone_id"]} if title else {}
    key = _name_binding_key({**entry, **place})
    for binding in summary["bindings"]:
        if _name_binding_key(binding) == key:
            break
    else:
        binding = {
            "unit": entry["unit"],
            "value_m": entry["value_m"],
            "value_text": entry["value_text"],
            "axis_from": entry["axis_from"],
            "axis_to": entry["axis_to"],
            "elevation_kind": entry["elevation_kind"],
            "level_id": entry["level_id"],
            "flags": list(entry["flags"]),
            "handles": [],
            "drawings": [],
            "assist_ref": entry["assist_ref"],
            "assist_refs": [],
        }
        if title:
            binding.update({
                "drawing_id": entry["drawing_id"],
                "formal_number": entry["formal_number"],
                "zone_id": entry["zone_id"],
                "zone": entry["zone"],
            })
        summary["bindings"].append(binding)
    binding["handles"].extend(handle for handle in entry["handles"] if handle not in binding["handles"])
    if entry["formal_number"] not in binding["drawings"]:
        binding["drawings"].append(entry["formal_number"])
    if entry["assist_ref"] and entry["assist_ref"] not in binding["assist_refs"]:
        binding["assist_refs"].append(entry["assist_ref"])
    binding["assist_ref"] = binding["assist_ref"] or entry["assist_ref"]


def _name_binding_key(binding: Mapping[str, Any]) -> tuple[Any, ...]:
    unit = binding["unit"]
    place = (binding.get("drawing_id"), binding.get("zone_id")) if unit == UNIT_TITLE_BLOCK else None
    return unit, place, binding["value_m"], binding["axis_from"], binding["axis_to"], binding["elevation_kind"]


def _gap_status(state: str, reason: str | None, payload: Mapping[str, Any]) -> str:
    if state == "accepted":
        return GAP_PROPOSAL
    if state == GAP_NOT_RUN or state == "not_attempted":
        return GAP_NOT_RUN
    if reason == NOT_STATED:
        return GAP_NOT_STATED
    if state == "abstained" and payload.get("candidates"):
        return GAP_CANDIDATES
    return GAP_UNRESOLVED


# --------------------------------------------------------------------------- A2 inputs


@dataclass(frozen=True)
class NoteClauseInput:
    """A sentence of a slab note to split. ``origin``: ``unparsed`` (the reader left it) or
    ``evaluation`` (any trigger sentence, given explicitly). ``pieces``: the parts of it the
    reader did not understand (``UnparsedClause.pieces``), which the answer must explain;
    not shown to the model."""

    text: str
    handles: tuple[str, ...]
    view_key: str
    origin: str = "unparsed"
    reader_reason: str | None = None
    note_scope: str | None = None
    item: str | None = None
    pieces: tuple[str, ...] = ()


_TRIGGER_RE = re.compile(r"标高|板厚|(?<![A-Za-z])[hH]\s*=")
_DIGIT_RE = re.compile(r"\d")


def unparsed_note_clauses(field: SlabField) -> tuple[NoteClauseInput, ...]:
    """The production input: what the slab reader could not parse."""

    return tuple(
        NoteClauseInput(
            text=clause.text,
            handles=tuple(clause.handles),
            view_key=field.view_key,
            origin="unparsed",
            reader_reason=clause.reason,
            note_scope=clause.note_scope,
            item=clause.item,
            pieces=tuple(clause.pieces),
        )
        for clause in field.unparsed_clauses
    )


def trigger_note_clauses(view: SubView) -> tuple[NoteClauseInput, ...]:
    """Every note sentence of the view with 标高 / 板厚 / ``h=`` and a digit, parsed or not
    (evaluation input: the reader's own results serve as the answer key)."""

    found: list[NoteClauseInput] = []
    for clause in note_clauses(view):
        if _TRIGGER_RE.search(clause.text) and _DIGIT_RE.search(clause.text):
            found.append(NoteClauseInput(
                text=clause.text,
                handles=tuple(clause.handles),
                view_key=view.key,
                origin="evaluation",
                note_scope=clause.note_scope,
                item=clause.item,
            ))
    return tuple(dict.fromkeys(found))


# --------------------------------------------------------------------------- A2 task


NOTE_CLAUSE_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["clauses"],
    "properties": {
        "clauses": {
            "type": "array",
            "maxItems": 40,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["clause_id", "parts"],
                "properties": {
                    "clause_id": {"type": "string", "maxLength": 16},
                    "parts": {
                        "type": "array",
                        "maxItems": 8,
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["quantity", "value_text", "scope_kind", "scope_texts", "axis_from", "axis_to"],
                            "properties": {
                                "quantity": {"type": "string", "enum": ["top_elevation", "slab_thickness", "other"]},
                                "value_text": {"type": ["string", "null"], "maxLength": 40},
                                "scope_kind": {"type": "string", "enum": ["default", "room", "axis_range", "other"]},
                                "scope_texts": {"type": "array", "maxItems": 8, "items": {"type": "string", "maxLength": 40}},
                                "axis_from": {"type": ["string", "null"], "maxLength": 8},
                                "axis_to": {"type": ["string", "null"], "maxLength": 8},
                            },
                        },
                    },
                },
            },
        }
    },
}

NOTE_CLAUSE_INSTRUCTIONS = (
    "下面是一张结构板平面图说明里的句子（clauses）。把每句拆成若干条“适用范围 + 取值”，每个取值一条 part。"
    "views 给出各子图的图名、轴号 axes 和平面上的房间/部位文字 room_labels，仅供对照；不要据此补写句子里没有的内容。"
)

NOTE_CLAUSE_RULES = (
    "clause_id 取自 clauses，每个 clause 最多回答一次；一句里有几个取值就给几条 part，没有可拆的取值时 parts 填空列表。",
    "quantity：top_elevation（板面或结构标高，单位米）、slab_thickness（板厚，单位毫米）、other（其他数值，不拆）。",
    "value_text 从句子原样抄写完整的一项取值，连同正负号；写成范围的（如“22.500-23.000”）整段照抄，不要只抄一端；"
    "相对标高（如“H-0.050”）连同字母一起抄。带“约”“不小于”“≥”等限定词的数不要拆。",
    "scope_kind：default（未注明处、其余、全部，或句子没有给这个取值限定范围）、room（某些房间或部位）、axis_range（某轴线范围）、other。"
    "句子给某个取值写了房间或轴线的，不能填 default。",
    "scope_texts 从句子原样抄写范围文字，房间名逐个列出；scope_kind 为 axis_range 时另填 axis_from、axis_to（句子里写的轴号），其他情况两者填 null。",
    "范围在本图上找不到也照实拆出，不要改写，不要补充句子里没有的范围或轴号。",
)

NOTE_CLAUSE_EXAMPLE = {
    "clauses": [
        {
            "clause_id": "c1",
            "parts": [
                {"quantity": "top_elevation", "value_text": "3.950", "scope_kind": "room", "scope_texts": ["设备间"], "axis_from": None, "axis_to": None},
                {"quantity": "slab_thickness", "value_text": "150", "scope_kind": "axis_range", "scope_texts": ["C-D轴"], "axis_from": "C", "axis_to": "D"},
            ],
        }
    ]
}

_QUANTITY = {"top_elevation": QUANTITY_TOP_ELEVATION, "slab_thickness": QUANTITY_THICKNESS}


class NoteClauseTask(SchemaTask):
    """A2: split a slab-note sentence the reader could not parse (design 5.2)."""

    task_id = NOTE_CLAUSE_TASK_ID
    prompt_version = NOTE_CLAUSE_PROMPT_VERSION
    answer_schema = NOTE_CLAUSE_SCHEMA
    instructions = NOTE_CLAUSE_INSTRUCTIONS
    task_label = "板说明条款拆解"
    rules = NOTE_CLAUSE_RULES
    rules_version = NOTE_CLAUSE_RULES_VERSION
    answer_example = NOTE_CLAUSE_EXAMPLE
    enabled_by_default = False
    thinking = THINKING

    def __init__(self, *, thinking: str = THINKING) -> None:
        self.thinking = thinking

    def expected_items(self, candidates: Any) -> Sequence[ExpectedItem]:
        context = _context(candidates, _A2)
        return tuple(
            ExpectedItem(alias, clause.subject_ref, clause.fingerprint) for alias, clause in context.clauses.items()
        )

    def verify(self, answer: Mapping[str, Any], candidates: Any) -> Sequence[AssistItemResult]:
        return verify_note_clause(answer, candidates)


@dataclass(frozen=True)
class _PlanLabel:
    text: str
    handles: tuple[str, ...]


@dataclass(frozen=True)
class _ClauseContext:
    clause: NoteClauseInput
    drawing_id: str
    formal_number: str
    view_title: str | None
    axes: Mapping[str, str]
    labels: tuple[_PlanLabel, ...]
    subject_ref: str
    fingerprint: str


@dataclass(frozen=True)
class _NoteContext:
    drawing_id: str
    formal_number: str
    clauses: Mapping[str, _ClauseContext]
    refs: frozenset[str]


class NoteClauseJob(NamedTuple):
    task: NoteClauseTask
    candidates: AssistCandidates
    budget: AssistBudget


def build_note_clause_task(
    views: SubView | Sequence[SubView],
    *,
    clauses: Sequence[NoteClauseInput] | None = None,
    thinking: str = THINKING,
) -> NoteClauseJob | None:
    """Task, candidates and budget of one drawing's A2 call; None when nothing is left to
    split. ``clauses`` defaults to the reader's ``unparsed_clauses`` of every slab view."""

    candidates = note_clause_candidates(views, clauses=clauses)
    if candidates is None:
        return None
    task = NoteClauseTask(thinking=thinking)
    return NoteClauseJob(task, candidates, suggested_budget(task))


def note_clause_candidates(
    views: SubView | Sequence[SubView],
    *,
    clauses: Sequence[NoteClauseInput] | None = None,
) -> AssistCandidates | None:
    """Pure: one drawing's clauses with the axes and room labels of their views."""

    views = [views] if isinstance(views, SubView) else list(views)
    if not views:
        return None
    drawing_ids = {view.sheet.drawing_id for view in views}
    if len(drawing_ids) != 1:
        raise ValueError("one A2 call covers one drawing")
    drawing_id = views[0].sheet.drawing_id
    formal_number = views[0].sheet.formal_number
    by_key = {view.key: view for view in views}
    if clauses is None:
        clauses = [clause for view in views for clause in unparsed_note_clauses(read_slab_notes(view))]
    clauses = [clause for clause in clauses if clause.view_key in by_key]
    if not clauses:
        return None
    refs = _Refs("q")
    view_alias = {view.key: f"V{index}" for index, view in enumerate(views, start=1)}
    labels = {view.key: _plan_labels(view) for view in views}
    view_rows = []
    for view in views:
        axes = _view_axes(view)
        rooms = [label.text for label in labels[view.key] if _ROOM_SUFFIX_RE.search(label.text)]
        by_orientation = [[label for label, orientation in axes.items() if orientation == wanted] for wanted in ("x", "y")]
        view_rows.append({
            "view": view_alias[view.key],
            "title": view.title.text if view.title is not None else None,
            "axes": " | ".join(" ".join(labels) for labels in by_orientation if labels),
            "room_labels": rooms[:MAX_ROOM_LABELS],
        })
        for label in labels[view.key]:
            for handle in label.handles:
                refs.add(_cad(drawing_id, handle))
    contexts: dict[str, _ClauseContext] = {}
    clause_rows = []
    for index, clause in enumerate(clauses, start=1):
        alias = f"c{index}"
        for handle in clause.handles:
            refs.add(_cad(drawing_id, handle))
        view = by_key[clause.view_key]
        title = view.title.text if view.title is not None else None
        axes = _view_axes(view)
        # Staleness key: what the clause's parts are checked against (the pieces the reader
        # left, the title, axes and plan labels of its view), not only its text.
        fingerprint = _digest([
            drawing_id, clause.view_key, clause.text, clause.handles, clause.pieces, clause.reader_reason, title,
            sorted(axes.items()), [(label.text, label.handles) for label in labels[clause.view_key]],
        ])
        contexts[alias] = _ClauseContext(
            clause=clause,
            drawing_id=drawing_id,
            formal_number=formal_number,
            view_title=title,
            axes=axes,
            labels=labels[clause.view_key],
            subject_ref=_cad(drawing_id, clause.handles[0]) if clause.handles else _cad(drawing_id, "0"),
            fingerprint=fingerprint,
        )
        clause_rows.append({"id": alias, "view": view_alias[clause.view_key], "text": clause.text})
    view = {"sheet": formal_number, "views": view_rows, "clauses": clause_rows}
    context = _NoteContext(drawing_id, formal_number, contexts, frozenset(refs.by_ref))
    return AssistCandidates(view=view, refs=refs.table(), context={_A2: context})


def _view_axes(view: SubView) -> dict[str, str]:
    """Axis label → orientation of the labels drawn once on the view: ``x`` for vertical
    axis lines (they mark positions along x), ``y`` for horizontal ones."""

    seen: dict[str, set[str]] = {}
    for axis in view.axes:
        if axis.label:
            seen.setdefault(axis.label, set()).add(_AXIS_ORIENTATION.get(axis.orientation, axis.orientation))
    ordered = sorted(seen, key=lambda label: (not label[:1].isdigit(), int(label) if label.isdigit() else 0, label))
    return {label: next(iter(seen[label])) for label in ordered if len(seen[label]) == 1}


def _plan_labels(view: SubView) -> tuple[_PlanLabel, ...]:
    """Short CJK texts on the plan (not notes, not the title), as the slab reader matches rooms."""

    note_handles = {handle for block in (*view.notes, *view.shared_notes) for handle in block.handles}
    title_handles = set(view.title.handles) if view.title is not None else set()
    found: dict[str, list[str]] = {}
    for entity in view.texts():
        handle = owner_handle(entity)
        if handle in note_handles or handle in title_handles:
            continue
        text = _room_key(entity.text.value)
        if _CJK_LABEL_RE.match(text):
            found.setdefault(text, []).append(handle)
    return tuple(_PlanLabel(text, tuple(dict.fromkeys(handles))) for text, handles in found.items())


def _room_key(text: str) -> str:
    folded = unicodedata.normalize("NFKC", text or "").strip()
    return folded[:-1] if folded.endswith("处") and len(folded) > 2 else folded


def verify_note_clause(answer: Mapping[str, Any], candidates: Any) -> list[AssistItemResult]:
    """A2 business checks (module docstring); one result per answered part."""

    context: _NoteContext = _context(candidates, _A2)
    entries = answer.get("clauses") if isinstance(answer, Mapping) else None
    entries = entries if isinstance(entries, list) else []
    duplicated = find_duplicates(entry.get("clause_id") for entry in entries if isinstance(entry, Mapping))
    results: list[AssistItemResult] = []
    done: set[str] = set()
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        alias = str(entry.get("clause_id"))
        clause = context.clauses.get(alias)
        if clause is None:
            results.append(AssistItemResult.dropped(f"{STRAY_PREFIX}{alias}", ReasonCode.UNKNOWN_ID))
            continue
        if alias in done:
            continue
        done.add(alias)
        parts = [part for part in entry.get("parts") or () if isinstance(part, Mapping)]
        if alias in duplicated:
            results.append(AssistItemResult.dropped(
                alias, ReasonCode.DUPLICATE_ID, subject_ref=clause.subject_ref, fingerprint=clause.fingerprint
            ))
            continue
        seen: set[tuple[Any, ...]] = set()
        judged: list[tuple[AssistItemResult, tuple[tuple[int, int], ...]]] = []
        for index, part in enumerate(parts):
            item_id = alias if index == 0 else f"{alias}#{index + 1}"
            key = (part.get("quantity"), part.get("value_text"), part.get("scope_kind"), tuple(part.get("scope_texts") or ()), part.get("axis_from"), part.get("axis_to"))
            if key in seen:
                judged.append((AssistItemResult.dropped(
                    item_id, ReasonCode.DUPLICATE_ID, subject_ref=clause.subject_ref, fingerprint=clause.fingerprint
                ), ()))
                continue
            seen.add(key)
            judged.append(_judge_part(context, clause, item_id, part))
        results.extend(_whole_clause(clause, judged))
    return results


def _judge_part(
    context: _NoteContext, clause: _ClauseContext, item_id: str, part: Mapping[str, Any]
) -> tuple[AssistItemResult, tuple[tuple[int, int], ...]]:
    """The part's result and, when accepted, the places where its value holds (start, end)."""

    text = clause.clause.text
    quantity = _QUANTITY.get(str(part.get("quantity")))
    if quantity is None:
        return AssistItemResult.abstained(item_id, NOT_A_SLAB_VALUE, subject_ref=clause.subject_ref, fingerprint=clause.fingerprint), ()
    scope_kind = str(part.get("scope_kind"))
    if scope_kind == "other":
        return AssistItemResult.abstained(item_id, SCOPE_OTHER, subject_ref=clause.subject_ref, fingerprint=clause.fingerprint), ()
    if scope_kind in ("room", "axis_range") and "分别" in unicodedata.normalize("NFKC", text):
        return AssistItemResult.abstained(item_id, RESPECTIVE_SCOPES, subject_ref=clause.subject_ref, fingerprint=clause.fingerprint), ()
    checks = Checks(item_id)
    value_text = part.get("value_text")
    value: dict[str, Any] = {}
    if checks.run("value_present", None if isinstance(value_text, str) and value_text.strip() else ReasonCode.VALUE_MISSING):
        value = _check_value(checks, quantity, value_text.strip(), text)
    if not checks.ok:
        return checks.result(subject_ref=clause.subject_ref, fingerprint=clause.fingerprint), ()
    scope_texts = [str(item) for item in part.get("scope_texts") or ()]
    # A number written twice holds when one of its places passes every check; a place that
    # passes them but cannot be told (_ABSTAIN) abstains when no other place holds. Every
    # place is tried: those passing are where the value holds (``_whole_clause``).
    tried: list[tuple[Checks, dict[str, Any], _Place]] = []
    for place in _places(value_text.strip(), text, quantity):
        attempt = Checks(item_id)
        attempt.passed.extend(checks.passed)
        scope = _check_place(
            attempt, clause, quantity, value, place, scope_kind, scope_texts, part.get("axis_from"), part.get("axis_to")
        )
        tried.append((attempt, scope, place))
    if not tried:
        checks.run(CheckName.VERBATIM, ReasonCode.VALUE_NOT_VERBATIM)
        return checks.result(subject_ref=clause.subject_ref, fingerprint=clause.fingerprint), ()
    passed = [found for found in tried if found[0].ok]
    checks, scope, place = next((found for found in passed if _ABSTAIN not in found[1]), passed[0] if passed else tried[0])
    if _ABSTAIN in scope:
        return AssistItemResult.abstained(item_id, scope[_ABSTAIN], subject_ref=clause.subject_ref, fingerprint=clause.fingerprint), ()
    held = tuple((found[2].start, found[2].end) for found in passed)
    evidence = [_cad(clause.drawing_id, handle) for handle in clause.clause.handles]
    evidence += scope.pop("label_refs", [])
    kind = _part_kind(text, place) if quantity == QUANTITY_TOP_ELEVATION else None
    flags: list[str] = []
    if quantity == QUANTITY_THICKNESS and value.get("value") is not None:
        low, high = SLAB_THICKNESS_RANGE_MM
        if not low <= value["value"] <= high:
            flags.append(FLAG_IMPLAUSIBLE_THICKNESS)
    if scope.get("binding") == BINDING_UNLOCATED:
        flags.append(BINDING_UNLOCATED)
    payload = {
        "drawing_id": clause.drawing_id,
        "formal_number": clause.formal_number,
        "view_key": clause.clause.view_key,
        "clause_text": text,
        "handles": list(clause.clause.handles),
        "origin": clause.clause.origin,
        "quantity": quantity,
        **value,
        "elevation_kind": kind,
        "applies": (
            quantity == QUANTITY_THICKNESS or (kind in APPLICABLE_ELEVATION_KINDS and value.get("relative_to") is None)
        ),
        **scope,
    }
    return checks.result(
        payload=payload,
        evidence_refs=[ref for ref in dict.fromkeys(evidence) if ref in context.refs],
        subject_ref=clause.subject_ref,
        fingerprint=clause.fingerprint,
        flags=flags,
    ), held


def _whole_clause(
    clause: _ClauseContext, judged: Sequence[tuple[AssistItemResult, tuple[tuple[int, int], ...]]]
) -> list[AssistItemResult]:
    """The accepted parts together answer the whole clause, or none is told. Every number of
    it that is a value (``_number_spans``) is where one of them holds (``number_unanswered``:
    ``结构标高:7.750,卫生间降板50`` answered with 7.750 alone would give the toilets 7.750);
    every piece the reader did not understand holds one's value, room or axis range, or is
    only remarks (``reader_piece_unanswered``). A part held in a piece the reader found far
    from the view's level abstains ``far_from_view_elevation`` (the reader also knows the
    level of a title naming none)."""

    text = clause.clause.text
    results = [result for result, _ in judged]
    held = {index: spans for index, (result, spans) in enumerate(judged) if result.state is ItemState.ACCEPTED}
    pieces = {piece: [(found.start(), found.end()) for found in re.finditer(re.escape(piece), text)] for piece in clause.clause.pieces}
    if clause.clause.reader_reason == UNPARSED_FAR_FROM_LEVEL:
        far = [span for spans in pieces.values() for span in spans]
        lost = any(not spans for spans in pieces.values())
        for index, spans in list(held.items()):
            if lost or any(_inside(span, far) for span in spans):
                results[index] = AssistItemResult.abstained(
                    results[index].item_id, FAR_FROM_VIEW_ELEVATION, subject_ref=clause.subject_ref, fingerprint=clause.fingerprint
                )
                del held[index]
    covered = [span for spans in held.values() for span in spans]
    accepted = [results[index] for index in held]
    reason = None
    if not all(_inside(span, covered) for span in _number_spans(text)):
        reason = NUMBER_UNANSWERED
    elif not all(_piece_answered(piece, spans, covered, accepted) for piece, spans in pieces.items()):
        reason = READER_PIECE_UNANSWERED
    if reason is not None:
        for index in held:
            results[index] = AssistItemResult.abstained(
                results[index].item_id, reason, subject_ref=clause.subject_ref, fingerprint=clause.fingerprint
            )
    return results


def _inside(span: tuple[int, int], spans: Iterable[tuple[int, int]]) -> bool:
    return any(start <= span[0] and span[1] <= end for start, end in spans)


def _piece_answered(
    piece: str, spans: Sequence[tuple[int, int]], covered: Sequence[tuple[int, int]], accepted: Sequence[AssistItemResult]
) -> bool:
    """A piece the reader did not understand holds an accepted part's value, room (卫生间处 for
    卫生间) or axis range, or says nothing but remarks (详见建施)."""

    if any(_inside(value, spans) for value in covered):
        return True
    folded = normalise_value(piece)
    if not _FILLER_RE.sub("", _REMARK_RE.sub(" ", folded)):
        return True
    for result in accepted:
        payload = result.payload
        names = [normalise_value(name) for name in payload.get("scope_texts") or ()] if payload.get("scope_kind") == SCOPE_ROOM else []
        if any(name and name in folded for name in names):
            return True
        axis = payload.get("axis_range")
        if axis is not None and check_axis_range(*axis["labels"], [piece]) is None:
            return True
    return False


def _check_value(checks: Checks, quantity: str, value_text: str, text: str) -> dict[str, Any]:
    folded = normalise_value(value_text)
    if quantity == QUANTITY_THICKNESS:
        if checks.run(CheckName.VALUE_PATTERN, check_pattern(value_text, THICKNESS_PATTERN)) and checks.run(
            CheckName.VERBATIM, check_number_verbatim(value_text, [text])
        ):
            number = float(folded)
            return {"value_text": value_text, "value": number, "low": number, "high": number, "relative_to": None}
        return {}
    ranged = _RANGE_RE.fullmatch(folded)
    if ranged is not None:
        if checks.run(CheckName.VALUE_PATTERN, check_pattern(value_text, ELEVATION_RANGE_PATTERN)) and checks.run(
            CheckName.VERBATIM, check_verbatim(value_text, [text])
        ):
            low, high = sorted((float(ranged.group(1)), float(ranged.group(2))))
            return {"value_text": value_text, "value": None, "low": low, "high": high, "relative_to": None}
        return {}
    relative = _RELATIVE_RE.fullmatch(folded)
    if relative is not None:
        if checks.run(CheckName.VALUE_PATTERN, check_pattern(value_text, RELATIVE_ELEVATION_PATTERN)) and checks.run(
            CheckName.VERBATIM, check_verbatim(value_text, [text])
        ):
            delta = float(relative.group(2).replace(" ", ""))
            return {"value_text": value_text, "value": None, "low": None, "high": None, "relative_to": relative.group(1), "relative_delta_m": delta}
        return {}
    if checks.run(CheckName.VALUE_PATTERN, check_pattern(value_text, ELEVATION_PATTERN)) and checks.run(
        CheckName.VERBATIM, check_number_verbatim(value_text, [text])
    ):
        number = 0.0 if folded.startswith("±") else float(folded)
        return {"value_text": value_text, "value": number, "low": number, "high": number, "relative_to": None}
    return {}


@dataclass(frozen=True)
class _Place:
    """Where a value is written in its clause. ``piece`` is the sentence part between
    separators holding it; ``before`` runs from the previous number (or the clause start)
    to it; ``lead`` from the end of the previous number's piece (or the clause start, or the
    bracket left open) to it, so the pieces without a number of their own before the value
    are its own (``跨度大于4.5m的板,板厚150``, ``电梯机房,排烟机房板面标高22.450``). A
    bracket right after the value (its unit allowed) whose next number is of the same kind,
    with no base word, is that number's (``板厚120(卫生间100)``): ``own_after`` is then the
    unit and ``trail`` the piece after the bracket. Otherwise ``own_after`` runs on to the
    next number or the piece's end, ``trail`` to the piece's end, and ``bracket`` holds the
    value's own bracket (``7.700(KL3)``, ``150(跨度大于4.5m)``). ``trail`` takes in the next
    piece when it glosses the value (``-0.050,即降板50``) or holds no number but ±0.000
    (``-0.050,以本层楼面为准``), unless it is only remarks (``7.750,楼面做法见建施``).
    ``follow`` is the pieces without a number after the value's (``板厚150,跨度大于4.5m时``,
    ``板厚150,用于卫生间``)."""

    start: int
    end: int
    before: str
    lead: str
    own_after: str
    trail: str
    bracket: str
    follow: str
    piece: str


def _places(value_text: str, text: str, quantity: str) -> list[_Place]:
    try:
        matches = [match for match in value_matches(value_text, [text]) if match.edges == (CLEAN, CLEAN)]
    except ValueError:
        return []
    numbers = _number_spans(text)
    return [_place(text, match.start, match.end, quantity, numbers) for match in matches]


def _place(text: str, start: int, end: int, quantity: str, numbers: Sequence[tuple[int, int]]) -> _Place:
    previous = max((stop for begin, stop in numbers if stop <= start), default=None)
    following = next((begin for begin, _ in numbers if begin >= end), len(text))
    separator = _SEGMENT_RE.search(text, end)
    piece_end = separator.start() if separator is not None else len(text)
    piece_start = max((found.end() for found in _SEGMENT_RE.finditer(text, 0, start)), default=0)
    lead_start = 0
    if previous is not None:
        found = _SEGMENT_RE.search(text, previous, start)
        lead_start = found.end() if found is not None else piece_start
    trail_end = piece_end
    if separator is not None:
        found = _SEGMENT_RE.search(text, separator.end())
        next_end = found.start() if found is not None else len(text)
        glossed = _GLOSS_RE.match(unicodedata.normalize("NFKC", text[separator.end():separator.end() + 4])) is not None
        next_piece = text[separator.end():next_end]
        bare = _DIGIT_RE.search(_ZERO_LEVEL_RE.sub("", unicodedata.normalize("NFKC", next_piece))) is None
        remark = not _FILLER_RE.sub("", _REMARK_RE.sub(" ", normalise_value(next_piece)))
        if glossed or (bare and not remark):
            trail_end = next_end
    own_after, trail, bracket = text[end:min(following, piece_end)], text[end:trail_end], ""
    opened = _bracket_after(text, end, piece_end, quantity)
    if opened is not None:
        inside = unicodedata.normalize("NFKC", text[opened[0] + 1:opened[1]])
        number = next(((begin, stop) for begin, stop in numbers if begin == following), None)
        yields = number is not None and opened[0] < following < opened[1] and _same_kind(text[number[0]:number[1]], quantity)
        if yields and _BASE_WORD_RE.search(inside) is None:
            own_after, trail = text[end:opened[0]], text[opened[1] + 1:trail_end]
        else:
            bracket = inside
    follow = text[piece_end:following] if following > piece_end else ""
    if following < len(text):
        follow = follow[:max((separator.start() for separator in _SEGMENT_RE.finditer(follow)), default=0)]
    return _Place(
        start, end, text[previous or 0:start], text[_bracket_start(text, lead_start, start):start],
        own_after, trail, bracket, follow, text[piece_start:piece_end],
    )


def _bracket_after(text: str, end: int, stop: int, quantity: str) -> tuple[int, int] | None:
    """The bracket opened right after a value, its unit and spaces allowed in between:
    where it opens and where it closes (or the piece ends)."""

    unit = _UNIT_RE[quantity].match(text, end, stop)
    index = unit.end() if unit is not None else end
    while index < stop and text[index].isspace():
        index += 1
    if index >= stop or text[index] not in "(（":
        return None
    depth = 0
    for close in range(index, stop):
        if text[close] in "(（":
            depth += 1
        elif text[close] in ")）":
            depth -= 1
            if depth == 0:
                return index, close
    return index, stop


def _bracket_start(text: str, start: int, end: int) -> int:
    """Just after the innermost bracket left open between ``start`` and ``end``, else ``start``."""

    opened: list[int] = []
    for index in range(start, end):
        if text[index] in "(（":
            opened.append(index + 1)
        elif text[index] in ")）" and opened:
            opened.pop()
    return opened[-1] if opened else start


def _same_kind(number: str, quantity: str) -> bool:
    shape = _ELEVATION_NUMBER_RE if quantity == QUANTITY_TOP_ELEVATION else _THICKNESS_NUMBER_RE
    return shape.fullmatch(unicodedata.normalize("NFKC", number)) is not None


def _number_spans(text: str) -> list[tuple[int, int]]:
    """The numbers of a clause that are values: not axis labels (``1-2轴``, ``A轴-C轴``) nor
    the digits of a mark (``LB1``, ``C30``) — those belong to the words around them — nor a
    condition: after 大于 / 小于 / 超过 / ≥ / ≤, or in metres (``跨度4.5m``, ``4米``) unless
    shaped as an elevation (``7.750m``)."""

    try:
        folded = normalise(text)
        axes = [folded.original_span(expression.start, expression.end) for expression in axis_expressions(text)]
    except ValueError:
        axes = []
    spans = []
    for match in _NUMBER_RUN_RE.finditer(text):
        start, end = match.span()
        if any(begin <= start < stop for begin, stop in axes):
            continue
        if _MARK_LETTER_RE.fullmatch(unicodedata.normalize("NFKC", text[start - 1:start])) is not None:
            continue
        if _CONDITION_BEFORE_RE.search(unicodedata.normalize("NFKC", text[max(0, start - 6):start])) is not None:
            continue
        after = unicodedata.normalize("NFKC", text[end:end + 3])
        if not _same_kind(match.group(), QUANTITY_TOP_ELEVATION) and _CONDITION_AFTER_RE.match(after) is not None:
            continue
        spans.append((start, end))
    return spans


def _check_place(
    checks: Checks,
    clause: _ClauseContext,
    quantity: str,
    value: Mapping[str, Any],
    place: _Place,
    scope_kind: str,
    scope_texts: Sequence[str],
    axis_from: Any,
    axis_to: Any,
) -> dict[str, Any]:
    """The checks that depend on where the value is written, its scope last; then what makes
    a passing place abstain (``_ABSTAIN``): a member in the value's own bracket, a second
    default of the clause, words after the value's piece that are not a remark
    (``_remarks_left``), an elevation far from the view title's."""

    text = clause.clause.text
    header = _HEADER_RE.match(unicodedata.normalize("NFKC", text))
    heading = header.group(1) if header is not None else None
    before = unicodedata.normalize("NFKC", place.before)
    if quantity == QUANTITY_THICKNESS:
        stated = "厚" in before or _H_EQUALS_RE.search(before) is not None or heading == "厚"
        checks.run("quantity_word", None if stated else QUANTITY_WORD_MISSING)
        member = _not_slab(_measured(before, header, _THICKNESS_WORD_RE), scope_texts)
    else:
        if value.get("relative_to") is None:
            checks.run("absolute", None if not _relative(text, place, header) else RELATIVE_WITHOUT_BASE)
        stated = "标高" in before or heading == "标高" or value.get("relative_to") is not None
        checks.run("quantity_word", None if stated else QUANTITY_WORD_MISSING)
        measured = _measured(before, header, _ELEVATION_WORD_RE)
        checks.run("slab_top", None if "梁顶" not in measured else BEAM_TOP_ELEVATION)
        member = _MEMBER_RE.search(measured) is not None or _TOP_NOT_SLAB_RE.search(measured) is not None
        member = member or _has_mark(measured)
    checks.run("slab_member", None if not member else OTHER_MEMBER_VALUE)
    if not checks.ok:
        return {}
    if _MEMBER_RE.search(place.bracket) is not None or _has_mark(place.bracket, slabs=True):
        return {_ABSTAIN: MEMBER_IN_BRACKET}
    relative = value.get("relative_to") is not None
    scope = _check_scope(checks, clause, quantity, relative, scope_kind, scope_texts, axis_from, axis_to, place)
    if not checks.ok:
        return {}
    if scope_kind == "default" and _another_default(clause, quantity, place):
        return {_ABSTAIN: SEVERAL_DEFAULTS}
    axes = None if scope_kind in ("default", "room") else (str(axis_from), str(axis_to))
    if _remarks_left(clause, quantity, place, scope_kind, scope_texts, axes, relative):
        return {_ABSTAIN: WORDS_AFTER_VALUE}
    absolute = quantity == QUANTITY_TOP_ELEVATION and value.get("low") is not None
    if absolute and _far_from_view(clause, value["low"], value["high"]):
        return {_ABSTAIN: FAR_FROM_VIEW_ELEVATION}
    return scope


def _relative(text: str, place: _Place, header: re.Match[str] | None) -> bool:
    """The number is a difference or stands on another base: ``-0.050`` read out of
    ``H-0.050``; a difference word before it (比, 降, 高出, 差, 下调, 低0.050); a second base
    after the clause's own 标高 (``板面标高为楼面标高-0.050``, ``结构标高=建筑标高-0.050``,
    ``板面标高为楼面-0.050``) or right before the number (``标高:卫生间为本层标高-0.050``);
    in the rest of its piece (``trail``: with the next piece when that glosses the value or
    holds no number but ±0.000) a base (楼面, 本层, 楼层, 完成面, 地面, 建筑, ±0.000:
    ``7.700(本层楼面为±0.000)``, ``7.700建筑``, ``-0.050,以本层楼面为准``) or 相对 / 低于 /
    高出 / 以下 / 以…计 / 以…为准 / 差 / 下调 (``-0.050(相对本层楼面)``, ``0.050以下``,
    ``0.300,高出屋面``). A heading (``结构标高:``) is not a second 标高, and 建筑找坡 is no
    base (``屋面为建筑找坡标高26.200`` is an elevation)."""

    if _LETTER_BASE_RE.search(unicodedata.normalize("NFKC", text[:place.start])) is not None:
        return True
    before = unicodedata.normalize("NFKC", place.before)
    if _RELATIVE_WORD_RE.search(before) is not None:
        return True
    if header is not None and before.startswith(header.group(0)):
        before = before[header.end():]
    first = before.find("标高")
    if first >= 0 and _SECOND_BASE_RE.search(before, first + len("标高")) is not None:
        return True
    if _BASE_BEFORE_RE.search(before) is not None:
        return True
    trail = unicodedata.normalize("NFKC", place.trail)
    return _BASE_WORD_RE.search(trail) is not None or _AFTER_RELATIVE_RE.search(trail) is not None


def _measured(before: str, header: re.Match[str] | None, word: re.Pattern[str]) -> str:
    """The words naming what the number measures: from the last stop (separator, colon,
    bracket, space, a number that is not a mark's) to the first quantity word after it
    (板 in ``板厚度h=``, 墙 in ``,墙厚``, 梁面 in ``,梁面标高``, 轴KL3顶 in
    ``1-2轴KL3顶标高``). Without one there, the words from the stop to the number together
    with those before the last quantity word, else the heading's (梁面 and 其余 in
    ``梁面标高:卫生间7.700,其余7.750``; 梁顶 in ``梁顶标高:7.700`` and ``标高:梁顶7.700``)."""

    tail = _after_last_stop(before)
    found = word.search(tail)
    if found is not None:
        return tail[:found.start()]
    marks = [match.start() for match in word.finditer(before)]
    head = before[:marks[-1]] if marks else header.string[:header.start(1)] if header is not None else ""
    return f"{_after_last_stop(head)}|{tail}"


def _after_last_stop(text: str) -> str:
    stops = [match.end() for match in _SUBJECT_STOP_RE.finditer(text)]
    return text[stops[-1]:] if stops else text


def _not_slab(measured: str, scope_texts: Sequence[str]) -> bool:
    """What a 厚 / ``h=`` measures is the slab: a word ending in 板 (板, 楼板, 现浇板, 悬挑板),
    the floor's own words or nothing, once the answered places, 其余 / 未注明 and 除…外 are
    taken out. A place (主楼, 人防区, 电梯机房) is left to the scope checks; anything else is
    another member: 回填层厚, 保温层厚, 防水层厚, 墙厚, 垫层厚."""

    for words in measured.split("|"):
        words = normalise_value(words)
        for item in sorted({normalise_value(item) for item in scope_texts}, key=len, reverse=True):
            words = words.replace(item, "") if item else words
        words = _FILLER_RE.sub("", _DEFAULT_PHRASE_RE.sub("", _EXCEPT_RE.sub("", words)))
        floor = _FLOOR_WORD_RE.sub("", _RANGE_WORD_RE.sub("", words))
        if words and not words.endswith("板") and floor and _PLACE_END_RE.search(words) is None:
            return True
    return False


def _has_mark(text: str, slabs: bool = False) -> bool:
    """A member's mark (KL3, KZ1, WKL2): not a concrete grade (C30), a zone or an axis
    (A1区, A1轴), nor — unless ``slabs`` — a slab's, whose letters end in B (LB1, WB2)."""

    for found in _MARK_RE.finditer(unicodedata.normalize("NFKC", text)):
        letters = found.group(1).upper()
        if (letters == "C" and len(found.group()) == 3) or (letters.endswith("B") and not slabs):
            continue
        return True
    return False


def _another_default(clause: _ClauseContext, quantity: str, place: _Place) -> bool:
    """Another number of the clause, of the same kind and a different value, whose piece
    names no place either (``现浇板h=120,楼板厚度150``, ``板面结构标高7.750,建筑标高7.800``):
    neither is the floor's default."""

    text = clause.clause.text
    numbers = _number_spans(text)
    own = {float(unicodedata.normalize("NFKC", text[start:end])) for start, end in numbers if place.start <= start < place.end}
    for start, end in numbers:
        if place.start <= start < place.end or not _same_kind(text[start:end], quantity):
            continue
        if float(unicodedata.normalize("NFKC", text[start:end])) in own:
            continue
        if not _unexplained(clause, quantity, _place(text, start, end, quantity, numbers), "default"):
            return True
    return False


def _far_from_view(clause: _ClauseContext, low: float, high: float) -> bool:
    """The view title names elevations (``标高7.750m处``) and the value lies further than
    ``VIEW_ELEVATION_TOL_M`` from each: whatever the wording, it is not that floor's slab."""

    title = normalise_value(clause.view_title or "")
    levels = [float(found.group(1)) for found in _TITLE_ELEVATION_RE.finditer(title)]
    return bool(levels) and all(
        level < low - VIEW_ELEVATION_TOL_M or level > high + VIEW_ELEVATION_TOL_M for level in levels
    )


def _check_scope(
    checks: Checks,
    clause: _ClauseContext,
    quantity: str,
    relative: bool,
    scope_kind: str,
    scope_texts: Sequence[str],
    axis_from: Any,
    axis_to: Any,
    place: _Place,
) -> dict[str, Any]:
    text = clause.clause.text
    if scope_kind == "default":
        left = _unexplained(clause, quantity, place, scope_kind, relative=relative)
        if not checks.run("scope_default", None if not left else SCOPE_NOT_DEFAULT):
            return {}
        # The default needs no place; words like 未注明处 are kept only as written.
        kept = [item for item in scope_texts if check_text_substring(item, [text]) is None]
        return {"scope_kind": "default", "scope_texts": kept, "binding": "default"}
    if scope_kind == "room" and not checks.run("scope_present", None if scope_texts else SCOPE_MISSING):
        return {}
    verbatim = all(check_text_substring(item, [text]) is None for item in scope_texts)
    if not checks.run("scope_verbatim", None if verbatim else SCOPE_NOT_VERBATIM):
        return {}
    scope: dict[str, Any] = {"scope_kind": scope_kind, "scope_texts": list(scope_texts)}
    if scope_kind == "room":
        places = all(_is_place(name) for name in scope_texts)
        if not checks.run("scope_place", None if places else SCOPE_NOT_PLACE):
            return {}
        if not _paired(checks, clause, quantity, relative, scope_kind, scope_texts, place):
            return {}
        wanted = {_room_key(name) for name in scope_texts}
        found = [label for label in clause.labels if label.text in wanted]
        missing = sorted(wanted - {label.text for label in found})
        scope["scope_kind"] = SCOPE_ROOM
        scope["binding"] = BINDING_LABELS_FOUND if found else BINDING_UNLOCATED
        scope["labels_found"] = [label.text for label in found]
        scope["labels_missing"] = missing
        scope["label_refs"] = [_cad(clause.drawing_id, handle) for label in found for handle in label.handles]
        return scope
    if not checks.run("axis_range_complete", None if axis_from and axis_to else AXIS_RANGE_INCOMPLETE):
        return {}
    first, last = str(axis_from), str(axis_to)
    if not checks.run(CheckName.AXIS_LABEL, check_axis_range(first, last, [text])):
        return {}
    if not _paired(checks, clause, quantity, relative, scope_kind, scope_texts, place, (first, last)):
        return {}
    if not checks.run("axis_on_drawing", None if first in clause.axes and last in clause.axes else AXIS_NOT_ON_DRAWING):
        return {}
    if not checks.run("axis_orientation", None if clause.axes[first] == clause.axes[last] else AXIS_ORIENTATION_MIXED):
        return {}
    scope["scope_kind"] = SCOPE_AXIS_RANGE
    scope["binding"] = BINDING_AXIS_LOCATED
    scope["axis_range"] = {"labels": [first, last], "orientation": clause.axes[first]}
    return scope


def _is_place(name: str) -> bool:
    """A room scope names a place: no axis, mark, member, condition, qualifier (仅, 局部, 跨度,
    图示 …), default or exception phrase in it, and, once the floor's words are out, it ends
    like a place (卫生间, 电梯机房, 降板区, 主楼). 结构标高, 其余现浇板面, 1-2轴卫生间,
    跨度大于4.5m的卫生间, 卫生间悬挑板, 屋顶 are not; nor is a text of the plan that ends
    otherwise (板面通长筋, 余同, 吊环 are labels of the plan as much as 卫生间 is)."""

    folded = _room_key(normalise_value(name))
    if not folded or "轴" in folded or _has_mark(folded) or _MEMBER_RE.search(folded) is not None:
        return False
    if any(pattern.search(folded) is not None for pattern in (_NOT_PLACE_RE, _CONDITION_RE, _DEFAULT_PHRASE_RE, _EXCEPT_RE)):
        return False
    rest = _FILLER_RE.sub("", _FLOOR_WORD_RE.sub(" ", folded))
    return bool(rest) and _PLACE_END_RE.search(rest) is not None


def _paired(
    checks: Checks,
    clause: _ClauseContext,
    quantity: str,
    relative: bool,
    scope_kind: str,
    scope_texts: Sequence[str],
    place: _Place,
    axes: tuple[str, str] | None = None,
) -> bool:
    """A scope belongs to the value written after it, before any other number, and is the
    whole place written for the value (``_unexplained``)."""

    paired = all(check_text_substring(item, [place.before]) is None for item in scope_texts)
    if axes is not None:
        paired = paired and check_axis_range(*axes, [place.before]) is None
    paired = paired and not _unexplained(clause, quantity, place, scope_kind, scope_texts, axes, relative)
    return checks.run("scope_paired", None if paired else SCOPE_NOT_PAIRED)


def _unexplained(
    clause: _ClauseContext,
    quantity: str,
    place: _Place,
    scope_kind: str,
    scope_texts: Sequence[str] = (),
    axes: tuple[str, str] | None = None,
    relative: bool = False,
) -> str:
    """The whitelist: what is written for the value (``lead`` and ``own_after`` without the
    value's unit) that the answer does not explain (``_marker``, ``_left``). A condition in
    the pieces after the value's (``板厚150,跨度大于4.5m时``) is never explained."""

    condition = _CONDITION_RE.search(unicodedata.normalize("NFKC", place.follow))
    if condition is not None:
        return condition.group()
    after = unicodedata.normalize("NFKC", place.own_after)
    marker = _marker(f"{place.lead}{clause.clause.text[place.start:place.end]}{after}", scope_kind)
    if marker:
        return marker
    unit = _UNIT_RE[quantity].match(after)
    words = f"{place.lead} {after[unit.end():] if unit is not None else after}"
    return _left(clause, words, scope_kind, scope_texts, axes, relative, quantity == QUANTITY_THICKNESS)


def _remarks_left(
    clause: _ClauseContext,
    quantity: str,
    place: _Place,
    scope_kind: str,
    scope_texts: Sequence[str] = (),
    axes: tuple[str, str] | None = None,
    relative: bool = False,
) -> str:
    """What the pieces without a number after the value's (``follow``) say besides a note's
    remarks (``_REMARK_RE``: 详见结施, 配筋见平面图, 钢筋双层双向, 梁顶与板顶平齐) and what
    the answer explains (``_marker``, ``_left``; for a default 除注明外, 未注明者): 用于卫生间,
    局部建筑找坡, 见卫生间详图, 如图所示."""

    return _marker(place.follow, scope_kind) or _left(
        clause, _REMARK_RE.sub(" ", normalise_value(place.follow)), scope_kind, scope_texts, axes, relative,
        quantity == QUANTITY_THICKNESS,
    )


def _marker(words: str, scope_kind: str) -> str:
    """A symbol marking an area, never explained: a bracket holding only punctuation
    (``图中(+)``, ``图中[ ]``) and, for a default, a lone + or / (``图中/板厚``)."""

    words = normalise_value(words)
    found = _EMPTY_BRACKET_RE.search(words) or (_LONE_MARK_RE.search(words) if scope_kind == "default" else None)
    return found.group() if found is not None else ""


def _left(
    clause: _ClauseContext,
    words: str,
    scope_kind: str,
    scope_texts: Sequence[str] = (),
    axes: tuple[str, str] | None = None,
    relative: bool = False,
    member_slabs: bool = False,
) -> str:
    """What of ``words`` the answer does not explain. Out go the answered place — for a
    default 其余 / 未注明 (with 部分 / 房间 / 处 / 者 after them), 除…外 / 楼梯间以外 and the
    whole drawing (本图范围, 全图范围, 本层范围); for a room part its scope texts; for an axis
    part the axis expressions within its range and the 至 / 到 between them (not its scope
    texts: ``1-2轴悬挑板`` leaves 悬挑板); for both 图示 / 之间 / 范围 — then the brackets that
    only include places (``(含前室)``, ``(不含前室)``), the floor's own words
    (``_FLOOR_WORD_RE``: 板, 现浇板, 板面, 结构, 建筑, 找坡, 标高, 厚, ``h=``, mm, 混凝土, C30,
    均为 …), 降板 / 沉箱 for a relative value, for a room or axis part the words of the view
    title — words of two characters or more, each written in one run of it, as the slab
    reader reads an axis clause (楼梯电梯 on 楼梯、电梯机房屋面现浇板配筋图; not 高处 on
    标高7.750m处…) —, and punctuation and spaces. A default's 楼面 stays on a roof's plan
    (屋面, 屋顶 in the view title), its 屋面 on any other (标高7.750m处…, 二层…); 顶板 is the
    floor's own only on a roof's plan or one naming 顶板. A thickness's member word right
    before 板 stays for a room or axis part (1-2轴雨篷板 under …现浇板及雨篷板配筋图:
    ``MEMBER_SLAB_STEMS``, the reader's). Anything left is a place the answer does not name:
    悬挑板, 人防区, 主楼, 卫生间, 局部, 跨度大于4.5m, 图示范围, an axis, a mark, ▲."""

    rest = normalise_value(words)
    if relative:
        rest = _SUNKEN_SLAB_RE.sub(" ", rest)
    title = normalise_value(clause.view_title or "")
    level = ""
    if scope_kind == "default":
        rest = _WHOLE_RANGE_RE.sub(" ", _DEFAULT_PHRASE_RE.sub(" ", _EXCEPT_RE.sub(" ", rest)))
        other = "楼面" if _ROOF_TITLE_RE.search(title) else "屋面"
        level = other if other in rest else ""
    elif axes is None:
        for item in sorted({normalise_value(item) for item in scope_texts}, key=len, reverse=True):
            rest = rest.replace(item, " ") if item else rest
    else:
        wanted = {normalise_value(label) for label in axes}
        try:
            expressions = axis_expressions(rest)
        except ValueError:
            return rest
        for expression in reversed(expressions):
            if set(expression.labels) <= wanted:
                rest = f"{rest[:expression.start]}\0{rest[expression.end:]}"
        rest = _AXIS_JOIN_RE.sub("", rest).replace("\0", " ")
    members = ""
    if scope_kind != "default":
        if member_slabs:
            members = "".join(found.group() for found in _MEMBER_SLAB_RE.finditer(rest))
        rest = _RANGE_WORD_RE.sub(" ", rest)
    if _TOP_SLAB_TITLE_RE.search(title):
        rest = rest.replace("顶板", " ")
    rest = _FLOOR_WORD_RE.sub(" ", _drop_inclusions(rest))
    if scope_kind != "default":
        runs = _CJK_RUN_RE.findall(title)
        rest = _CJK_RUN_RE.sub(lambda run: " " if _repeats_title(run.group(), runs) else run.group(), rest)
    return level + members + _FILLER_RE.sub("", rest)


def _repeats_title(words: str, runs: Sequence[str]) -> bool:
    index = 0
    while index < len(words):
        size = next((n for n in range(len(words) - index, 1, -1) if any(words[index:index + n] in run for run in runs)), 0)
        if not size:
            return False
        index += size
    return True


def _drop_inclusions(text: str) -> str:
    """``text`` without the brackets that only add places to the one before them:
    ``卫生间(含前室(走道))``, ``卫生间(不含前室)``."""

    while (found := _INCLUSION_RE.search(text)) is not None:
        depth, end = 0, len(text)
        for index in range(found.start(), len(text)):
            if text[index] == "(":
                depth += 1
            elif text[index] == ")":
                depth -= 1
                if depth == 0:
                    end = index + 1
                    break
        text = f"{text[:found.start()]}|{text[end:]}"
    return text


def _part_kind(text: str, place: _Place) -> str:
    """The kind words of the piece holding the value; without any, the slope method of the
    sentence when it names only one (``屋面采用结构找坡,屋面标高见22.500-23.000``)."""

    kind = _elevation_kind(place.piece)
    if kind != KIND_UNSPECIFIED:
        return kind
    slopes = [found for word, found in (("结构找坡", KIND_STRUCTURAL_SLOPE), ("建筑找坡", KIND_ARCHITECTURAL_SLOPE)) if word in text]
    return slopes[0] if len(slopes) == 1 else KIND_UNSPECIFIED


def _elevation_kind(text: str) -> str:
    if "结构找坡" in text:
        return KIND_STRUCTURAL_SLOPE
    if "建筑找坡" in text:
        return KIND_ARCHITECTURAL_SLOPE
    if "建筑" in text and "标高" in text:
        return KIND_ARCHITECTURAL
    if "结构标高" in text:
        return KIND_STRUCTURAL
    if "板面标高" in text or "板顶标高" in text:
        return KIND_SLAB_TOP
    return KIND_UNSPECIFIED


# --------------------------------------------------------------------------- A2 overlay


def note_clause_overlay(outcome: AssistOutcome | None, candidates: AssistCandidates) -> dict[str, Any]:
    """JSON-ready A2 result for the slab extractor: per clause, the parts with their states."""

    context: _NoteContext = _context(candidates, _A2)
    items = list(outcome.items) if outcome is not None else []
    refs: dict[str, str] = {}
    if outcome is not None and outcome.usable:
        refs = {proposal.item_id: proposal.record_id for proposal in outcome.proposals()}
    clauses = []
    for alias, clause in context.clauses.items():
        parts = [
            {
                "item_id": item.item_id,
                "state": str(item.state),
                "reason": item.drop_reason,
                "payload": dict(item.payload),
                "evidence_refs": list(item.evidence_refs),
                "flags": list(item.flags),
                "assist_ref": refs.get(item.item_id),
            }
            for item in items
            if item.item_id == alias or item.item_id.startswith(f"{alias}#")
        ]
        clauses.append({
            "clause": clause.clause.text,
            "subject_ref": clause.subject_ref,
            "view_key": clause.clause.view_key,
            "origin": clause.clause.origin,
            "state": parts[0]["state"] if len(parts) == 1 else ("split" if parts else GAP_NOT_RUN),
            "parts": parts,
        })
    return {
        "overlay_version": OVERLAY_VERSION,
        "task_id": NOTE_CLAUSE_TASK_ID,
        "prompt_version": outcome.prompt_version if outcome is not None else NOTE_CLAUSE_PROMPT_VERSION,
        "status": str(outcome.status) if outcome is not None else GAP_NOT_RUN,
        "drawing_id": context.drawing_id,
        "formal_number": context.formal_number,
        "clauses": clauses,
    }


# --------------------------------------------------------------------------- registration


def slab_views(port: Any, drawing_id: str) -> tuple[SubView, ...]:
    """The slab plans of one drawing, read through a sheet entity port."""

    from .entities import load_sheet
    from .subviews import split_sheet

    return tuple(view for view in split_sheet(load_sheet(port, drawing_id)).views if view.view_type == "slab_plan")


def level_alias_builder(build: Any) -> AssistCandidates | None:
    """Registry builder (scope ``project``): ``build.entities`` is the compiler sheet port."""

    port = getattr(build, "entities", None)
    return None if port is None else level_alias_candidates(level_alias_inputs(port))


def note_clause_builder(build: Any) -> AssistCandidates | None:
    """Registry builder (scope ``drawing``): the unparsed clauses of ``build.drawing_id``."""

    port = getattr(build, "entities", None)
    drawing_id = getattr(build, "drawing_id", None)
    if port is None or not drawing_id:
        return None
    views = slab_views(port, str(drawing_id))
    return note_clause_candidates(views) if views else None


def register(registry: Any, *, enabled_by_default: bool = False, replace: bool = False) -> tuple[Any, Any]:
    """Register A1 and A2 with an ``AssistRegistry``. The capability layer finds this module
    by its name (``assist_tasks.py``) and calls ``register(registry)``; builders receive an
    ``AssistBuild``."""

    level_alias = registry.register(
        LevelAliasTask(),
        enabled_by_default=enabled_by_default,
        scope="project",
        builder=level_alias_builder,
        description="柱表、图名里只写名称的标高 → 全项目标高表的一行（平面核对后才采用）",
        replace=replace,
    )
    note_clause = registry.register(
        NoteClauseTask(),
        enabled_by_default=enabled_by_default,
        scope="drawing",
        builder=note_clause_builder,
        description="板说明里规则未解析的句子 → 适用范围 + 逐字取值",
        replace=replace,
    )
    return level_alias, note_clause


__all__ = [
    "ARCHITECTURAL",
    "AXIS_NOT_IN_FRAME",
    "AXIS_NOT_ON_DRAWING",
    "AXIS_ORIENTATION_MIXED",
    "AXIS_OUTSIDE_LEVEL_ZONE",
    "AXIS_RANGE_INCOMPLETE",
    "BEAM_TOP_ELEVATION",
    "BREAKS_RANGE_ORDER",
    "CONTRADICTS_R3",
    "CONTRADICTS_SHEET_NOTE",
    "FAR_FROM_VIEW_ELEVATION",
    "FLAG_ARCHITECTURAL",
    "FRAME_MISMATCH",
    "LEVEL_ALIAS_PROMPT_VERSION",
    "LEVEL_ALIAS_RULES_VERSION",
    "LEVEL_ALIAS_TASK_ID",
    "MARK_CONTINUES_BEYOND",
    "MARK_NOT_ON_LEVEL_VIEW",
    "MARK_NOT_ON_PLANS",
    "MEMBER_IN_BRACKET",
    "NATURE_MISMATCH",
    "NOTE_CLAUSE_PROMPT_VERSION",
    "NOTE_CLAUSE_RULES_VERSION",
    "NOTE_CLAUSE_TASK_ID",
    "NOTE_ROOM_ONLY",
    "NOT_A_SLAB_VALUE",
    "NOT_STATED",
    "NO_MATCHING_LEVEL",
    "OTHER_MEMBER_VALUE",
    "OUTSIDE_BINDING_SCOPE",
    "QUANTITY_WORD_MISSING",
    "RELATIVE_WITHOUT_BASE",
    "RESPECTIVE_SCOPES",
    "ROOM_ONLY_LEVEL",
    "SCOPE_MISSING",
    "SCOPE_NOT_DEFAULT",
    "SCOPE_NOT_PAIRED",
    "SCOPE_NOT_VERBATIM",
    "SCOPE_OTHER",
    "SEVERAL_CANDIDATES",
    "SEVERAL_DEFAULTS",
    "SPLIT_ACROSS_BINDINGS",
    "THINKING",
    "VALUE_KIND_MISMATCH",
    "WORDS_AFTER_VALUE",
    "ZONE_MISMATCH",
    "AxisFrame",
    "ColumnPlanLevels",
    "LevelAliasInputs",
    "LevelAliasJob",
    "LevelAliasTask",
    "LevelOption",
    "LevelSaid",
    "MarkPlacement",
    "MentionUnit",
    "NameMention",
    "NoteClauseInput",
    "NoteClauseJob",
    "NoteClauseTask",
    "ZoneLabels",
    "build_level_alias_task",
    "build_note_clause_task",
    "level_alias_builder",
    "level_alias_candidates",
    "level_alias_inputs",
    "level_alias_overlay",
    "note_clause_builder",
    "note_clause_candidates",
    "note_clause_overlay",
    "register",
    "slab_views",
    "suggested_budget",
    "trigger_note_clauses",
    "unparsed_note_clauses",
    "verify_level_alias",
    "verify_note_clause",
]
