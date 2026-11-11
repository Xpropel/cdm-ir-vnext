"""``review.findings.pending``: what the read-only checks give as recordable for a plan that no open finding
records yet.

Called once after the findings are recorded and before they go on the drawings. The sources are the checks'
own conclusions, no judgment of its own: every candidate of plan.consistency_scan; the items of
review.requirements_against_plan written differently (stated_different), for part of the scope
(plan_covers_subset), bound to no member (plan_scope_unbound) or not at all (not_mentioned); what
review.plan_overview_check hands over in to_record; and, for every member an open finding cites, the
parameters review.member_against_plan finds not written, written differently or bound to no member. What the
checks leave to a reader (needs_review, check_applicability, a scan candidate marked 需复核) comes after,
not urged. Each item carries one sentence, a suggested category and severity, a plan anchor the record tool
accepts (paragraph and verbatim body quote, checked against the plan) and the evidence to cite.

An open finding of the same plan records an item when it
1. points at the item's place: its plan paragraph is one the item cites or hands out as its anchor (a
   borrowed one too; a scan candidate's include the overview line it contradicts); or its evidence (not the entries the record tool added itself) cites a handle on the
   same drawing or a fact (revision ignored) the item cites, a member's own fact included; for a member
   also its wording naming the member's mark; for a scan candidate with a word of its own (placeholder,
   place or use word, material grade) also a plan-internal finding whose wording carries that word; and
2. names the item's matter: for a requirement every term of the drawing's value (each number, in mm when
   it has a length unit; each grade or code such as C35, P6, HRB400E; an atlas number, 16G101 named by
   16G101-1 too; each word of the value cut at 或、及、和、与 and the enumeration comma, found whole;
   page or clause numbers and modal words such as 优先、不得 are not terms), or its facet when the value
   has no terms; for a scan candidate of one parameter every term of two of its differing values; for the
   other scan kinds one of the candidate's word, quantity or values; for a member the parameter's name and
   for an overview item a claim's name, a name also counting when half of its two-character pieces, and at
   least two, are found.
A finding at the item's place that names something else, or one that only names a requirement's facet, is
shown with the item (``same_place``) for the reader to judge and never records it; a withdrawn finding
records nothing. ``sections`` keeps the items the source places in those plan sections or their subsections
(a wording candidate the overview contradicts in the overview chapter too) and those the plan writes
nowhere. Read only, no model.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from jsonschema import Draft202012Validator

from cdm_ir.capabilities.column_slab_tools import COLUMN_INSTANCE_KIND, SCHEDULE_ROW_KIND, SLAB_INSTANCE_KIND
from cdm_ir.capabilities.envelope import (
    empty_counts,
    empty_refs,
    envelope_output_schema,
    host_rendered_bytes,
    wrap_error,
    wrap_ok,
    wrap_truncated,
)
from cdm_ir.capabilities.member_plan_tools import (
    MEMBER_AGAINST_PLAN_ID,
    MEMBERS_MAX,
    make_member_against_plan_executor,
)
from cdm_ir.capabilities.models import SCOPE_FIELDS, CapabilitySpec
from cdm_ir.capabilities.paging import INLINE_BUDGET, page_policy
from cdm_ir.capabilities.plan_consistency_tools import CONSISTENCY_ID
from cdm_ir.capabilities.plan_overview_tools import CAPABILITY_ID as OVERVIEW_ID
from cdm_ir.capabilities.plan_overview_tools import NEEDS_REVIEW as OVERVIEW_NEEDS_REVIEW
from cdm_ir.capabilities.plan_overview_tools import executors as overview_executors
from cdm_ir.capabilities.plan_tools import IncompletePlanIndexError, _context_scope, _resolve_index
from cdm_ir.capabilities.requirement_plan_tools import (
    CHECK_APPLICABILITY,
    NEEDS_REVIEW,
    NOT_MENTIONED,
    PLAN_COVERS_SUBSET,
    PLAN_SCOPE_UNBOUND,
    RECORD_AS,
    REQUIREMENTS_AGAINST_PLAN_ID,
    STATED_DIFFERENT,
    TOPICS,
    topic_items,
)
from cdm_ir.capabilities.review_findings_tools import compact_text, find_quote, plan_text_rows, schema_error
from cdm_ir.plan.consistency import KIND_MATERIAL, KIND_OVERVIEW, KIND_PLACEHOLDER, KIND_VALUES, scan_plan_consistency
from cdm_ir.plan.inbox import parse_inbox_document_cached
from cdm_ir.plan.normalize import normalize_plan_text
from cdm_ir.review.evidence_boxes import drawing_catalog, formal_number_label, resolve_drawing_id


PENDING_ID = "review.findings.pending"
ITEMS_MAX = 20
LIMIT_MAX = 40
TEXT_MAX = 160
QUOTE_MAX = 200  # review.findings.record's plan_anchor.quote
EVIDENCE_MAX = 6  # review.findings.record takes 1-6 evidence items per finding
SAME_PLACE_MAX = 2
MEMBERS_CHECKED_MAX = 8
RESPONSE_BUDGET = INLINE_BUDGET - 2_000  # room for the runtime's own warnings

OVERVIEW = "plan_overview"
MEMBERS = "members"
INTERNAL = "plan_internal"
GROUPS: dict[str, str] = {OVERVIEW: "工程概况", **TOPICS, MEMBERS: "问题库已引用的构件", INTERNAL: "方案内部"}

_URGED = (STATED_DIFFERENT, PLAN_COVERS_SUBSET, PLAN_SCOPE_UNBOUND, NOT_MENTIONED)
_LEFT_TO_READER = (NEEDS_REVIEW, CHECK_APPLICABILITY)
_SAID = {
    STATED_DIFFERENT: "方案写法不同",
    PLAN_COVERS_SUBSET: "方案只写了其中一部分",
    PLAN_SCOPE_UNBOUND: "方案的写法没说用于哪类构件或部位",
    NOT_MENTIONED: "方案未写",
    NEEDS_REVIEW: "需读原文核对",
    CHECK_APPLICABILITY: "只见于通用模板说明，先确认本工程是否有此构件或工况",
}
_MEMBER_RECORD_AS = {
    STATED_DIFFERENT: "drawing_conflict",
    PLAN_SCOPE_UNBOUND: "scope_mismatch",
    NOT_MENTIONED: "missing_in_plan",
}
_SEVERITY = {STATED_DIFFERENT: "high"}  # others medium; scan placeholders and wording low
_LOW_SCAN_KINDS = frozenset({KIND_PLACEHOLDER, KIND_OVERVIEW})
_WORD_KINDS = frozenset({KIND_PLACEHOLDER, KIND_OVERVIEW, KIND_MATERIAL})
_SEVERITY_RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3}
_MEMBER_KINDS = frozenset({SLAB_INSTANCE_KIND, COLUMN_INSTANCE_KIND, SCHEDULE_ROW_KIND})

_JSON_SCHEMA = "https://json-schema.org/draft/2020-12/schema"
PENDING_INPUT: dict[str, Any] = {
    "$schema": _JSON_SCHEMA,
    "type": "object",
    "additionalProperties": False,
    "required": ["inbox_entry_id"],
    "properties": {
        "inbox_entry_id": {
            "type": "string", "minLength": 1, "maxLength": 200, "description": "被审方案的 inbox_entry_id",
        },
        "topics": {
            "type": "array",
            "items": {"type": "string", "enum": list(GROUPS)},
            "minItems": 1,
            "uniqueItems": True,
            "description": (
                "只看这些来源（默认全部）：" + "；".join(f"{key} {label}" for key, label in GROUPS.items())
                + "；只审某个主题时传本主题相关的几项"
            ),
        },
        "sections": {
            "type": "array",
            "items": {"type": "string", "minLength": 1, "maxLength": 20, "pattern": r"^[0-9]+(\.[0-9]+)*$"},
            "minItems": 1,
            "maxItems": 20,
            "uniqueItems": True,
            "description": (
                "只列方案这些章节号（含其下小节，如 5.2、7.7）里写到的项，与工程概况不符的用语也算在概况一章；"
                "方案没写到的要求项与构件参数照常列出。只审方案某几章时传"
            ),
        },
        "offset": {
            "type": "integer", "minimum": 0, "maximum": 2000,
            "description": "从第几项起（上次返回的 next_offset），默认 0",
        },
        "limit": {
            "type": "integer", "minimum": 1, "maximum": LIMIT_MAX,
            "description": f"本页最多几项，默认 {ITEMS_MAX}",
        },
    },
}
PENDING_DATA_PROPERTIES: dict[str, Any] = {
    "inbox_entry_id": {"type": "string"},
    "pending": {"type": "array"},
    "review": {"type": "array"},
    "counts": {"type": "object"},
    "checked": {"type": "array"},
    "next_offset": {"type": ["integer", "null"]},
}
_VALIDATOR = Draft202012Validator(PENDING_INPUT)
NEXT_HINTS = [
    {"tool": "review.findings.record", "why": "要记的照该项 category、severity、plan_anchor 与 evidence 落库"},
    {"tool": "plan.read", "why": "方案内部候选与需复核的项先按 plan_anchor 读原文"},
    {"tool": "ui.reveal_findings", "why": "逐条决定完再上图"},
]


# --------------------------------------------------------------------------- terms a finding's wording may carry

_NUMBER = re.compile(
    r"(?<![\d.A-Za-z])(\d+(?:\.\d+)?)\s*"
    r"(mm|毫米|cm|厘米|m(?![m²³23A-Za-z])|米|°C|℃|°|度|%|‰|MPa|kN|min|h|d|s|天|小时|分钟)?"
)
_UNIT_MM = {"mm": 1.0, "毫米": 1.0, "cm": 10.0, "厘米": 10.0, "m": 1000.0, "米": 1000.0}
_CODE = re.compile(r"(?<![A-Za-z])[A-Z]{1,5}\d+(?:[A-Z](?![A-Za-z\d]))?")
_ATLAS = re.compile(r"(\d{2})\s*G\s*(\d{3})(?:\s*[-—–]\s*(\d))?")
_LOCATOR = re.compile(r"第\s*\d+\s*[页条款]")
_HAN = re.compile(r"[\u4e00-\u9fff]+(?:[A-Za-z][\u4e00-\u9fff]+)*")
_HAN_CUT = re.compile(r"[或及和与、]")
_QUALIFIERS = frozenset({"优先", "必须", "严禁", "不得", "不应", "不宜", "允许", "可以", "应当"})


def _code_terms(raw: str, *, drawn: bool) -> list[str]:
    """Atlas numbers, then numbers (lengths in mm; under 10 without a unit dropped) and grades or codes in the
    rest, so 16G101-1 does not also give 16 and G101; page and clause numbers are not terms. Read with the
    spaces kept: "IIa 20mm" is 20mm, not a code. An atlas a finding names gives both 16G101-1 and 16G101, so
    a drawing's 16G101 is named by either and its 16G101-1 by the volume only."""

    text = " ".join(normalize_plan_text(raw).split())
    found: list[str] = []
    for match in _ATLAS.finditer(text):
        family = f"{match.group(1)}G{match.group(2)}"
        volume = f"{family}-{match.group(3)}" if match.group(3) else ""
        found.extend([volume] if drawn and volume else [family, volume] if volume else [family])
    rest = _LOCATOR.sub(" ", _ATLAS.sub(" ", text))
    for match in _NUMBER.finditer(rest):
        number = float(match.group(1)) * _UNIT_MM.get(match.group(2) or "", 1.0)
        if number >= 10 or "." in match.group(1) or match.group(2):
            found.append(f"{number:g}")
    found.extend(match.group(0) for match in _CODE.finditer(rest))
    return list(dict.fromkeys(found))


def _word_found(word: str, text: str, loose: bool) -> bool:
    """A word found whole; a fixed name (``loose``: a parameter's, a claim's) also when half of its two-character
    pieces, and at least two, are (混凝土强度等级 in 混凝土等级 but not in 混凝土C35)."""

    if word in text:
        return True
    if not loose or len(word) <= 2:
        return False
    pieces = {word[at:at + 2] for at in range(len(word) - 1)}
    return sum(piece in text for piece in pieces) >= max(2, (len(pieces) + 1) // 2)


@dataclass(frozen=True)
class _Terms:
    codes: tuple[str, ...] = ()
    words: tuple[str, ...] = ()
    loose: bool = False  # a fixed name: half of its two-character pieces count
    every: bool = False  # a drawing's value: every code and every word, not one of them

    def __bool__(self) -> bool:
        return bool(self.codes or self.words)

    def named_in(self, finding: _Finding) -> bool:
        if self.every:
            return all(code in finding.codes for code in self.codes) and all(word in finding.text for word in self.words)
        return any(code in finding.codes for code in self.codes) or any(
            _word_found(word, finding.text, self.loose) for word in self.words
        )


def _terms(*texts: str, words: bool = True, loose: bool = False, every: bool = False) -> _Terms:
    joined = " ".join(text for text in texts if text)
    found: list[str] = []
    if words:
        for run in _HAN.findall(compact_text(joined)):
            found.extend(part for part in _HAN_CUT.split(run) if len(part) >= 2 and part not in _QUALIFIERS)
    return _Terms(tuple(_code_terms(joined, drawn=True)), tuple(dict.fromkeys(found)), loose, every)


def _mark_key(text: str) -> str:
    folded = re.sub(r"[\s_\-－—]", "", compact_text(text)).upper()
    return re.sub(r"(?<=[A-Z])0+(?=\d)", "", folded)


def _fact_key(ref: Any) -> str:
    return str(ref or "").strip().rsplit("@", 1)[0]


def _drawing_key(catalog: Mapping[str, Any], token: Any) -> str:
    text = str(token or "").strip()
    return (resolve_drawing_id(catalog, text) or formal_number_label(text)).upper() if text else ""


def _cites(evidence: Iterable[Any], catalog: Mapping[str, Any]) -> frozenset[str]:
    found: set[str] = set()
    for entry in evidence or ():
        if not isinstance(entry, Mapping) or entry.get("auto_added"):
            continue
        drawing = _drawing_key(catalog, entry.get("drawing_id"))
        found.update(f"h:{drawing}:{str(handle).strip().upper()}" for handle in entry.get("handles") or () if str(handle).strip())
        found.update(
            f"f:{_fact_key(ref)}" for ref in (*(entry.get("fact_refs") or ()), *(entry.get("object_refs") or ()))
            if str(ref).strip()
        )
    return frozenset(found)


# --------------------------------------------------------------------------- recorded findings and listed items


@dataclass(frozen=True)
class _Finding:
    title: str
    category: str
    text: str  # title, label, reason and suggestion, compact
    codes: frozenset[str]
    marks: str  # the same with separators and leading zeros of marks dropped
    paragraph: str
    cites: frozenset[str]


def _finding(record: Mapping[str, Any], catalog: Mapping[str, Any]) -> _Finding:
    joined = " ".join(str(record.get(key) or "") for key in ("title", "label", "reason", "suggestion"))
    text = compact_text(joined)
    anchor = record.get("plan_anchor") if isinstance(record.get("plan_anchor"), Mapping) else {}
    return _Finding(
        title=str(record.get("title") or ""),
        category=str(record.get("category") or ""),
        text=text,
        codes=frozenset(_code_terms(joined, drawn=False)),
        marks=_mark_key(text),
        paragraph=str(anchor.get("paragraph_id") or ""),
        cites=_cites(record.get("evidence") or (), catalog),
    )


@dataclass
class _Item:
    group: str
    source: str
    ref: str  # where the source tool lists it
    verdict: str
    what: str
    urged: bool
    category: str | None
    severity: str | None
    anchor: dict[str, Any] | None
    anchor_note: str
    evidence: list[dict[str, Any]]
    paragraphs: frozenset[str]
    cites: frozenset[str]
    terms: _Terms
    values: tuple[_Terms, ...] = ()  # one parameter's differing values: two must be named
    words: tuple[str, ...] = ()  # a plan-internal finding carrying one points at the same place
    marks: tuple[str, ...] = ()
    facet: str = ""  # a requirement's facet: a finding naming only it is shown, never records the item
    own: frozenset[str] = frozenset()  # the plan paragraphs the source itself cites (no borrowed anchor)
    chapters: frozenset[str] = frozenset()  # plan sections it is judged against: the overview, for its wording
    order: tuple[Any, ...] = ()
    same_place: list[str] = field(default_factory=list)


PLACE, FACET = 2, 1


def _place(finding: _Finding, item: _Item) -> int:
    """PLACE: the finding points at the item's place (plan paragraph, cited handle or fact, member mark, a
    plan-internal finding's word); FACET: it only names the requirement's facet; 0: neither."""

    if finding.paragraph and finding.paragraph in item.paragraphs:
        return PLACE
    if finding.cites & item.cites:
        return PLACE
    if any(re.search(rf"(?<![A-Z\d]){re.escape(mark)}(?!\d)", finding.marks) for mark in item.marks):
        return PLACE
    if finding.category == INTERNAL and any(word in finding.text for word in item.words):
        return PLACE
    return FACET if item.facet and _word_found(item.facet, finding.text, True) else 0


def _names(finding: _Finding, item: _Item) -> bool:
    if item.values:
        return sum(terms.named_in(finding) for terms in item.values) >= 2
    return item.terms.named_in(finding)


def _recorded(item: _Item, findings: Sequence[_Finding]) -> bool:
    """Whether an open finding at the item's place names it; the others at its place or naming its facet go
    to ``same_place`` (at its place first, then the ones naming its value)."""

    placed = [(place, finding) for finding in findings if (place := _place(finding, item))]
    if any(place == PLACE and _names(finding, item) for place, finding in placed):
        return True
    placed.sort(key=lambda pair: (-pair[0], not _names(pair[1], item)))
    item.same_place = list(dict.fromkeys(finding.title for _place_found, finding in placed))[:SAME_PLACE_MAX]
    return False


def _clip(text: Any, limit: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _anchor(rows: Sequence[Any], quote: Any, paragraph_id: Any, section: Any) -> dict[str, Any] | None:
    """The anchor review.findings.record accepts: a body quote of at most QUOTE_MAX characters found in the plan."""

    text = str(quote or "").strip()[:QUOTE_MAX].strip()
    found = find_quote(rows, text, str(paragraph_id or "").strip() or None) if text else None
    if found is None:
        return None
    return {"paragraph_id": found[0].paragraph_id, "section": str(section or "") or found[2], "quote": text}


def _card_anchor(rows: Sequence[Any], card: Mapping[str, Any]) -> dict[str, Any] | None:
    if card.get("source", "body") != "body":
        return None
    return _anchor(rows, card.get("quote"), card.get("paragraph_id"), card.get("section"))


def _own(cards: Iterable[Mapping[str, Any]]) -> frozenset[str]:
    return frozenset(str(card["paragraph_id"]) for card in cards if card.get("paragraph_id"))


def _paragraphs(cards: Iterable[Mapping[str, Any]], anchor: Mapping[str, Any] | None) -> frozenset[str]:
    """The plan paragraphs an item cites, the anchor it hands out (a borrowed one too) included."""

    return _own(cards) | ({str(anchor["paragraph_id"])} if anchor else frozenset())


def _in_sections(item: _Item, wanted: Sequence[str], section_of: Mapping[str, str]) -> bool:
    """Whether the item is written in one of the wanted plan sections (a section and its subsections); one
    the plan does not write anywhere is kept."""

    if not wanted or not (item.own or item.chapters):
        return True
    paths = [*(section_of.get(paragraph, "") for paragraph in item.own), *item.chapters]
    return any(path == prefix or path.startswith(f"{prefix}.") for path in paths for prefix in wanted)


def _record_evidence(entries: Iterable[Any]) -> list[dict[str, Any]]:
    shown = []
    for entry in entries or ():
        if not isinstance(entry, Mapping) or not entry.get("drawing_id"):
            continue
        item = {key: entry[key] for key in ("drawing_id", "handles", "fact_refs", "note") if entry.get(key)}
        if entry.get("text") and "note" not in item:
            item["note"] = _clip(entry["text"], 120)
        shown.append(item)
    return shown[:EVIDENCE_MAX]


# --------------------------------------------------------------------------- the sources


def _requirement_items(found: Mapping[str, Mapping[str, Any]], rows: Sequence[Any], catalog: Mapping[str, Any]) -> list[_Item]:
    items: list[_Item] = []
    for position, (topic, listed) in enumerate(found.items()):
        nearest: dict[str, dict[str, Any]] = {}  # facet → the plan's first body clause of that facet
        for entry in listed["items"]:
            for card in entry.get("plan") or ():
                anchor = _card_anchor(rows, card)
                if anchor is not None:
                    nearest.setdefault(entry["facet"], anchor)
                    break
        for entry in listed["items"]:
            verdict = entry["verdict"]
            if verdict not in (*_URGED, *_LEFT_TO_READER):
                continue
            urged = verdict in _URGED
            cards = entry.get("plan") or ()
            anchor = next((found for found in (_card_anchor(rows, card) for card in cards) if found), None)
            note = ""
            if anchor is None and entry["facet"] in nearest:
                anchor, note = nearest[entry["facet"]], f"借用方案写“{entry['facet']}”的同类条文作锚点（本项方案未写到）"
            elif anchor is None:
                note = "方案正文没有可引的同类条文：plan_anchor 引本主题相关章节的原文（先 plan.read）"
            said = _SAID[verdict]
            applicable = entry.get("if_applicable") or {}
            if applicable.get("record_as"):
                said += f"；适用时按 {applicable['verdict']} 记 {applicable['record_as']}"
            what = f"{listed['label']}·{entry['facet']}：图纸要求 {entry['requirement']}（{entry['scope']}），{said}"
            if entry.get("note"):
                what += f"；{entry['note']}"
            drawn = _terms(entry["requirement"], every=True)
            items.append(_Item(
                group=topic, source=REQUIREMENTS_AGAINST_PLAN_ID, ref=f"{topic} 第 {entry['item']} 项", verdict=verdict,
                what=_clip(what, TEXT_MAX), urged=urged,
                category=RECORD_AS.get(verdict) if urged else None,
                severity=_SEVERITY.get(verdict, "medium") if urged else None,
                anchor=anchor, anchor_note=note, evidence=_record_evidence(entry.get("evidence")),
                paragraphs=_paragraphs(cards, anchor), own=_own(cards),
                cites=_cites(entry.get("evidence") or (), catalog),
                terms=drawn or _terms(entry["facet"], loose=True), facet=entry["facet"] if drawn else "",
                order=(1, position, entry["item"]),
            ))
    return items


def _member_refs(findings: Sequence[Mapping[str, Any]], index: Any) -> list[str]:
    """Member facts (marked slabs, columns, column-table rows) the open findings cite, first cited first."""

    refs: dict[str, str] = {}
    for record in findings:
        for entry in record.get("evidence") or ():
            for ref in (entry.get("fact_refs") or ()) if isinstance(entry, Mapping) else ():
                key = _fact_key(ref)
                if key in refs:
                    continue
                fact = index.get(str(ref)) if index is not None else None
                if isinstance(fact, Mapping) and str(fact.get("fact_kind") or "") in _MEMBER_KINDS:
                    refs[key] = str(ref)
    return list(refs.values())


def _member_items(cards: Sequence[Mapping[str, Any]], rows: Sequence[Any], catalog: Mapping[str, Any]) -> list[_Item]:
    items: list[_Item] = []
    for position, card in enumerate(cards):
        mark = str(card.get("mark") or "")
        name = mark or str(card.get("member") or "构件")
        mentions = [found for found in (_anchor(rows, item.get("quote"), item.get("paragraph_id"), item.get("section"))
                                        for item in card.get("plan_mentions") or ()) if found]
        own = f"f:{_fact_key(card.get('fact_ref'))}"
        for number, entry in enumerate(card.get("items") or (), 1):
            verdict = entry["verdict"]
            if verdict not in (*_MEMBER_RECORD_AS, NEEDS_REVIEW):
                continue
            urged = verdict in _MEMBER_RECORD_AS
            cards_said = entry.get("plan") or ()
            anchor = next((found for found in (_card_anchor(rows, said) for said in cards_said) if found), None)
            note = ""
            if anchor is None and mentions:
                anchor, note = mentions[0], f"借用方案写到{name}或同类构件的句子作锚点"
            elif anchor is None:
                note = f"方案正文没有写到{name}的句子：plan_anchor 引相关章节的原文（先 plan.read）"
            what = f"{name}（{card.get('member') or '构件'}）{entry['parameter']}：图纸 {entry['drawing_value']}，{_SAID[verdict]}"
            if entry.get("note"):
                what += f"；{entry['note']}"
            items.append(_Item(
                group=MEMBERS, source=MEMBER_AGAINST_PLAN_ID, ref=f"{name}·{entry['parameter']}", verdict=verdict,
                what=_clip(what, TEXT_MAX), urged=urged,
                category=_MEMBER_RECORD_AS.get(verdict), severity=_SEVERITY.get(verdict, "medium") if urged else None,
                anchor=anchor, anchor_note=note, evidence=_record_evidence(entry.get("evidence")),
                paragraphs=_paragraphs(cards_said, anchor), own=_own(cards_said),
                cites=_cites(entry.get("evidence") or (), catalog) | {own},
                terms=_terms(entry["parameter"], loose=True), marks=(_mark_key(mark),) if mark else (),
                order=(2, position, number),
            ))
    return items


def _overview_items(data: Mapping[str, Any], rows: Sequence[Any], catalog: Mapping[str, Any]) -> list[_Item]:
    claims = {item.get("id"): item for item in data.get("items") or () if isinstance(item, Mapping)}
    items: list[_Item] = []
    for number, row in enumerate(data.get("to_record") or (), 1):
        finding = row.get("finding") or {}
        given = finding.get("plan_anchor") or {}
        named = [claims[claim] for claim in row.get("claims") or () if claim in claims]
        placed = _own([given, *(claim.get("plan") or {} for claim in named)])
        items.append(_Item(
            group=OVERVIEW, source=OVERVIEW_ID, ref=f"to_record 第 {number} 条", verdict=str(row.get("verdict") or ""),
            what=_clip(f"{finding.get('title')}：{finding.get('reason')}", TEXT_MAX), urged=True,
            category=finding.get("category"), severity=finding.get("severity"),
            anchor=_anchor(rows, given.get("quote"), given.get("paragraph_id"), given.get("section")), anchor_note="",
            evidence=_record_evidence(finding.get("evidence")), paragraphs=placed, own=placed,
            cites=_cites(finding.get("evidence") or (), catalog),
            terms=_terms(*(str(claim.get("claim") or "") for claim in named), loose=True) if named
            else _terms(str(finding.get("title") or ""), loose=True),
            order=(0, 0, number),
        ))
    for number, claim in enumerate(claims.values(), 1):
        if claim.get("verdict") != OVERVIEW_NEEDS_REVIEW:
            continue
        plan = claim.get("plan") or {}
        evidence = _record_evidence(claim.get("evidence"))
        items.append(_Item(
            group=OVERVIEW, source=OVERVIEW_ID, ref=f"items {claim.get('id')}", verdict=NEEDS_REVIEW,
            what=_clip(f"{claim.get('claim')}：{claim.get('verdict_text')}；{claim.get('reason')}", TEXT_MAX), urged=False,
            category=None, severity=None,
            anchor=_anchor(rows, plan.get("quote"), plan.get("paragraph_id"), plan.get("section")), anchor_note="",
            evidence=evidence, paragraphs=_own([plan]), own=_own([plan]),
            cites=_cites(evidence, catalog), terms=_terms(str(claim.get("claim") or ""), loose=True), order=(0, 1, number),
        ))
    return items


def _scan_items(candidates: Sequence[Mapping[str, Any]], rows: Sequence[Any], overview: str) -> list[_Item]:
    """``overview`` is the section path of the plan's overview chapter, which the wording candidates are judged
    against; their ``basis`` (the overview line they contradict) counts as one of their places."""

    items: list[_Item] = []
    for number, candidate in enumerate(candidates, 1):
        kind = str(candidate.get("kind") or "")
        values = [value for value in candidate.get("values") or () if isinstance(value, Mapping)]
        places = [*(candidate.get("places") or ()), *(place for value in values for place in value.get("places") or ()),
                  *([candidate["basis"]] if isinstance(candidate.get("basis"), Mapping) else [])]
        anchor = next((found for found in (
            _anchor(rows, place.get("quote"), place.get("paragraph_id"), place.get("section")) for place in places
        ) if found), None)
        words = tuple(dict.fromkeys(str(candidate[key]) for key in ("text", "word", "material") if candidate.get(key)))
        if kind == KIND_VALUES:
            spread = tuple(
                _terms(str(value.get("value") or ""), words=False, every=True) or _terms(str(value.get("value") or ""), every=True)
                for value in values
            )
            terms = _Terms()
        else:
            spread = ()
            terms = _terms(*words, str(candidate.get("quantity") or ""), *(str(value.get("value") or "") for value in values))
            terms = terms or _terms(str(candidate.get("statement") or ""), words=False)
        urged = not candidate.get("needs_review")
        items.append(_Item(
            group=INTERNAL, source=CONSISTENCY_ID, ref=f"候选 {number}（{kind}）", verdict="candidate" if urged else NEEDS_REVIEW,
            what=_clip(candidate.get("statement"), TEXT_MAX), urged=urged,
            category=INTERNAL if urged else None,
            severity=("low" if kind in _LOW_SCAN_KINDS else "medium") if urged else None,
            anchor=anchor, anchor_note="" if anchor else "候选原文不在正文段落里：先 plan.read 找到正文里的那句再引",
            evidence=[], paragraphs=_own(places), own=_own(places),
            chapters=frozenset({overview}) if kind == KIND_OVERVIEW and overview else frozenset(),
            cites=frozenset(), terms=terms, values=spread, words=words if kind in _WORD_KINDS else (),
            order=(3, 0, number),
        ))
    return items


# --------------------------------------------------------------------------- response


def _shown(item: _Item, number: int) -> dict[str, Any]:
    shown: dict[str, Any] = {"n": number, "topic": item.group, "source": item.source, "ref": item.ref,
                             "verdict": item.verdict, "what": item.what}
    if item.category:
        shown["category"] = item.category
    if item.severity:
        shown["severity"] = item.severity
    if item.anchor:
        shown["plan_anchor"] = item.anchor
    if item.anchor_note:
        shown["anchor_note"] = item.anchor_note
    if item.evidence:
        shown["evidence"] = item.evidence
    if item.same_place:
        shown["same_place"] = item.same_place
    return shown


def _order(item: _Item) -> tuple[Any, ...]:
    return (not item.urged, _SEVERITY_RANK.get(str(item.severity), 9), item.order)


def _respond(
    entry_id: str, listed: list[_Item], recorded: int, open_count: int, checked: list[dict[str, Any]],
    warnings: list[str], offset: int, limit: int,
) -> dict[str, Any]:
    urged = sum(item.urged for item in listed)
    left = len(listed) - urged

    def build(count: int) -> dict[str, Any]:
        page = listed[offset:offset + count]
        shown = [_shown(item, offset + index + 1) for index, item in enumerate(page)]
        following = offset + len(page)
        next_offset = following if following < len(listed) else None
        notes = list(warnings)
        if any(item.same_place for item in page):
            notes.append("same_place 是指向同一处或写到同一参数、但没写全这一项取值的已记问题；内容其实相同就不再记，在答复里说明已由哪条覆盖。")
        if next_offset is not None:
            notes.append(f"还有 {len(listed) - following} 项，用 offset={following} 继续。")
        data: dict[str, Any] = {
            "inbox_entry_id": entry_id,
            "pending": [entry for entry, item in zip(shown, page) if item.urged],
            "review": [entry for entry, item in zip(shown, page) if not item.urged],
            "counts": {"pending": urged, "review": left, "recorded": recorded, "open_findings": open_count},
            "checked": checked,
            "next_offset": next_offset,
        }
        refs = empty_refs()
        refs["facts"] = list(dict.fromkeys(
            ref for item in page for entry in item.evidence for ref in entry.get("fact_refs") or ()
        ))
        summary = (
            f"问题库还没记的可记项 {urged} 条、需复核 {left} 条（已记的 {recorded} 条已扣除）："
            "逐条决定记或不记，不记的在答复里一句话说明理由；需复核的读原文判断，能确认的照记，确认不了的不记并在答复里一句话说明。"
            if listed else f"核对工具给出的可记问题都已在问题库里（已记 {recorded} 条），可以上图。"
        )
        wrap = wrap_truncated if next_offset is not None else wrap_ok
        return wrap(
            PENDING_ID, summary, data,
            counts=empty_counts(total=len(listed), returned=len(page), truncated=next_offset is not None),
            refs=refs, warnings=notes, next_hints=NEXT_HINTS,
        )

    count = min(limit, max(len(listed) - offset, 0))
    envelope = build(count)
    while count > 1 and host_rendered_bytes(envelope) > RESPONSE_BUDGET:
        count -= 1
        envelope = build(count)
    return envelope


# --------------------------------------------------------------------------- the capability


def findings_pending_spec() -> CapabilitySpec:
    return CapabilitySpec(
        capability_id=PENDING_ID,
        version="1.0.0",
        category="deterministic_compute",
        discipline="common",
        purpose=(
            "全部问题记完、上图之前调一次：汇总只读核对工具对这份方案已给出的可记问题——plan.consistency_scan 的候选，"
            "review.requirements_against_plan 各主题里 stated_different / plan_covers_subset / plan_scope_unbound / "
            "not_mentioned 的项，review.plan_overview_check 的 to_record，问题库已引用的构件在 review.member_against_plan "
            "下未写、写法不同或作用域未绑定的参数——减去问题库里已记录（未撤回）的同一问题（指向同一方案段落或同一图纸引用，"
            "且写到该项的取值、参数或用语），列出尚未记录的：每项一句说明、建议 category 与 severity、可直接用的 plan_anchor "
            "与 evidence；needs_review、check_applicability 与标“需复核”的候选另列在后、不催记；指向同一处或写到同一参数、"
            "但没写全这一项取值的已记问题列在 same_place。topics 只看部分来源，sections 只列方案某几章里写到的项；"
            f"每页最多 {LIMIT_MAX} 项；不调用模型，不写入"
        ),
        input_schema=PENDING_INPUT,
        output_schema=envelope_output_schema(PENDING_DATA_PROPERTIES),
        scopes=tuple(sorted(SCOPE_FIELDS)),
        prerequisites=(),
        consumes=("GroundFact", "inbox_reference", "ReviewFinding"),
        emits=(),
        read_only=True,
        deterministic=True,
        idempotent=True,
        concurrency_safe=True,
        risk="low",
        timeout_seconds=120,
        validators=("input_schema", "output_schema"),
        invalidation=("ground", "inbox_reference", "review_findings"),
        failure_modes=("invalid_input", "not_found", "precondition_missing"),
        evidence_requirements=("permission_header", "scope"),
        derivation_outputs=("none",),
        result_size_policy=page_policy(LIMIT_MAX),
    )


def make_findings_pending_executor(
    *,
    findings_store: Any | None = None,
    plan_inbox: Any | None = None,
    compiler_outputs_dir: Any | None = None,
    bound_index: Any | None = None,
    image_reads: Any | None = None,
) -> Callable[[Mapping[str, Any], Any], dict[str, Any]]:
    overview = overview_executors(
        plan_inbox=plan_inbox, compiler_outputs_dir=compiler_outputs_dir, image_reads=image_reads,
    )[OVERVIEW_ID]
    member = make_member_against_plan_executor(
        plan_inbox=plan_inbox, compiler_outputs_dir=compiler_outputs_dir, bound_index=bound_index, image_reads=image_reads,
    )

    def execute_findings_pending(parameters: Mapping[str, Any], context: Any) -> dict[str, Any]:
        invalid = schema_error(PENDING_ID, _VALIDATOR, parameters)
        if invalid is not None:
            return invalid
        if findings_store is None:
            return wrap_error(PENDING_ID, "precondition_missing", "审查问题库不可用：工程运行目录未就绪。")
        if plan_inbox is None:
            return wrap_error(PENDING_ID, "precondition_missing", "资料收件箱不可用：工程运行目录未就绪。")
        entry_id = str(parameters.get("inbox_entry_id") or "").strip()
        document = plan_inbox.get_document(entry_id)
        if document is None:
            return wrap_error(
                PENDING_ID, "not_found", f"未知 inbox_entry_id：{entry_id}。",
                recovery_hint="先用 ui.catalog.documents 或 plan.list 取得 inbox_entry_id。",
            )
        try:
            parsed = parse_inbox_document_cached(document)
        except Exception as error:  # noqa: BLE001 - an unreadable plan is a precondition, not a crash
            return wrap_error(PENDING_ID, "precondition_missing", "方案原文无法解析。", details={"reason": type(error).__name__})
        wanted = set(parameters.get("topics") or GROUPS)
        rows = plan_text_rows(parsed)
        catalog = drawing_catalog(compiler_outputs_dir)
        records = findings_store.query(inbox_entry_id=entry_id, status="open")
        findings = [_finding(record, catalog) for record in records]
        index = _resolve_index(context, bound_index)
        items: list[_Item] = []
        checked: list[dict[str, Any]] = []
        warnings: list[str] = []

        def not_run(tool: str, reason: str) -> None:
            checked.append({"tool": tool, "status": "not_run", "reason": reason})
            warnings.append(f"{tool} 没有运行（{reason}），它会给出的项不在本清单里。")

        if OVERVIEW in wanted:
            answer = overview({"inbox_entry_id": entry_id}, context)
            if answer.get("status") == "error":
                not_run(OVERVIEW_ID, str((answer.get("error") or {}).get("message") or "调用失败"))
            else:
                found = _overview_items(answer.get("data") or {}, rows, catalog)
                items.extend(found)
                checked.append({"tool": OVERVIEW_ID, "status": "ok", "items": len(found)})
        topics = [key for key in TOPICS if key in wanted]
        if topics and index is None:
            not_run(REQUIREMENTS_AGAINST_PLAN_ID, "图纸事实索引不可用")
        elif topics:
            try:
                by_topic = topic_items(
                    parsed, index, _context_scope(context), topics=topics, image_reads=image_reads,
                    compiler_outputs_dir=compiler_outputs_dir,
                )
            except IncompletePlanIndexError:
                not_run(REQUIREMENTS_AGAINST_PLAN_ID, "图纸事实索引不支持完整扫描")
            else:
                found = _requirement_items(by_topic, rows, catalog)
                items.extend(found)
                checked.append({"tool": REQUIREMENTS_AGAINST_PLAN_ID, "status": "ok", "topics": topics, "items": len(found)})
                unchecked = max(listed["unchecked"] for listed in by_topic.values())
                if unchecked:
                    reason = "转写未开启" if not any(listed["transcripts_shown"] for listed in by_topic.values()) else "未转写"
                    warnings.append(
                        f"方案有 {unchecked} 张图片{reason}：not_mentioned 只说明正文和已转写的图片里没写，"
                        "相关章节有这些图片的照 review.findings.record 的图片规则记 needs_confirmation。"
                    )
        if MEMBERS in wanted:
            refs = _member_refs(records, index)
            cards: list[Mapping[str, Any]] = []
            for start in range(0, min(len(refs), MEMBERS_CHECKED_MAX), MEMBERS_MAX):
                answer = member({"inbox_entry_id": entry_id, "fact_refs": refs[start:start + MEMBERS_MAX]}, context)
                if answer.get("status") == "error":
                    not_run(MEMBER_AGAINST_PLAN_ID, str((answer.get("error") or {}).get("message") or "调用失败"))
                    break
                cards.extend((answer.get("data") or {}).get("members") or ())
            if len(refs) > MEMBERS_CHECKED_MAX:
                warnings.append(f"问题库引用了 {len(refs)} 个构件，只核对了前 {MEMBERS_CHECKED_MAX} 个；其余用 review.member_against_plan 核对。")
            found = _member_items(cards, rows, catalog)
            items.extend(found)
            checked.append({"tool": MEMBER_AGAINST_PLAN_ID, "status": "ok", "members": len(cards), "items": len(found)})
        if INTERNAL in wanted:
            scan = scan_plan_consistency(parsed)
            label = (scan.coverage.get("overview") or {}).get("section")
            chapter = next((row[0].section_path for row in rows if label and row[2] == label), "")
            found = _scan_items(scan.candidates, rows, chapter)
            items.extend(found)
            checked.append({"tool": CONSISTENCY_ID, "status": "ok", "items": len(found)})
            if any(item.group == INTERNAL and item.urged for item in items):
                warnings.append("plan_internal 的候选先用 plan.read 读两处原文，确认同一对象、同一工况再记；对象或工况不同的不记。")
        sections = list(parameters.get("sections") or ())
        if sections:
            section_of = {row[0].paragraph_id: row[0].section_path for row in rows}
            items = [item for item in items if _in_sections(item, sections, section_of)]
            warnings.append(
                f"只列方案第 {'、'.join(sections)} 节里写到的项（与工程概况不符的用语也算在概况一章），"
                "以及方案没写到的要求项与构件参数。"
            )
        listed = sorted((item for item in items if not _recorded(item, findings)), key=_order)
        recorded = len(items) - len(listed)
        offset = int(parameters.get("offset") or 0)
        limit = int(parameters.get("limit") or ITEMS_MAX)
        return _respond(entry_id, listed, recorded, len(records), checked, warnings, offset, limit)

    execute_findings_pending.capability_id = PENDING_ID  # type: ignore[attr-defined]
    execute_findings_pending.enabled = True  # type: ignore[attr-defined]
    execute_findings_pending.read_only = True  # type: ignore[attr-defined]
    execute_findings_pending.deterministic = True  # type: ignore[attr-defined]
    return execute_findings_pending


def executors(
    *,
    findings_store: Any | None = None,
    plan_inbox: Any | None = None,
    compiler_outputs_dir: Any | None = None,
    index: Any | None = None,
    image_reads: Any | None = None,
) -> dict[str, Callable[..., dict[str, Any]]]:
    return {PENDING_ID: make_findings_pending_executor(
        findings_store=findings_store, plan_inbox=plan_inbox, compiler_outputs_dir=compiler_outputs_dir,
        bound_index=index, image_reads=image_reads,
    )}


__all__ = [
    "GROUPS",
    "ITEMS_MAX",
    "LIMIT_MAX",
    "PENDING_ID",
    "PENDING_INPUT",
    "executors",
    "findings_pending_spec",
    "make_findings_pending_executor",
]
