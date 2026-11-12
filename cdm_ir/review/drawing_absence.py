"""Claims in a finding's wording that the drawings lack something, checked against drawing text.

``图纸集未见剪力墙``, ``03/12 未注明后浇带``: the subject is the drawing set or a
numbered drawing, the verb says "not there", the object is the noun phrase that
follows. The object is searched in the Ground index; only text that an approved
drawing-side extractor read off a sheet counts, never plan, transcript or
model-written records. A claim the drawings contradict keeps the finding out of
the store. A claim that names no searchable object, or that cannot be checked,
lets the finding through unchanged.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from cdm_ir.ground.index.sqlite_index import fact_drawing_key
from cdm_ir.review.evidence_boxes import (
    BOX_FACT_ORIGINS,
    CROSS_SHEET_VALUE_KIND,
    DrawingInfo,
    approved_drawing_writers,
    resolve_drawing_id,
)


ABSENCE_CONTRADICTED = "absence_contradicted"
ABSENCE_HINT = (
    "图纸里有该对象（见 rejected[].hits）；若说的是某构件或某张图没写，写明构件和图号再记，"
    "不要写图纸没有。"
)
CLAIM_FIELDS = ("title", "reason", "suggestion")
HITS_SHOWN = 3
EXCERPT_CHARS = 40
CLAIM_CHARS = 40
SEARCH_LIMIT = 200
RECORDS_LOADED_MAX = 200
_LOAD_BATCH = 50
_MIN_HAN = 2

_NUMBER = r"(?<!\d)\d{1,2}\s*/\s*\d{1,2}(?!\d)"
_NUMBERED = rf"{_NUMBER}(?:\s*《[^》]{{1,40}}》)?"
_SUBJECT = (
    rf"(?P<numbers>{_NUMBERED}(?:\s*[、,，和及与]\s*{_NUMBERED})*)\s*(?:图(?!纸))?"
    r"|(?P<set>(?:全套|整套|本套|该套|全部|所有|各张|本工程|本项目|本|\d+\s*张)?(?:结构)?"
    r"(?:图纸集|施工图纸|结构图纸|设计图纸|图纸|施工图|结构图|设计图))"
    r"|(?P<bare>各图|图中|图上|图面|图内)"
)
_FILLER = r"(?:\s*(?:之中|里面|上面|中|上|里|内))?(?:\s*(?:完全|根本|同样|确实|均|都|也|亦|并|全|皆|尚|仍|还|确)){0,2}\s*"
_VERB = (
    r"未见(?:有|到)?|未发现|未出现|未标注|未注明|未标明|未给出|未表示|未示出|未绘(?:制|出)?|未画出?|未显示"
    r"|未列(?:出|入)?|未提及"
    r"|没有(?:写明|注明|标注|标明|给出|表示|示出|画出|绘制|显示|列出|提及|出现|发现)?"
    r"|无(?![法需须关误论疑异效从非据])"
)
_CLAIM = re.compile(rf"(?:{_SUBJECT}){_FILLER}(?P<verb>{_VERB})")
# 图纸 / 图中 name the drawing set only at the head of a clause: after 写明 / 凡 / 建筑 / 附 / 示意
# they paraphrase a drawing note, name other drawings or a picture of the plan.
_CLAUSE_LEADS = frozenset("但而且故即则经查在从于另并又按据")
# 方案与图纸、方案和 06/33: a comparison or a joint subject, not the drawings alone.
_JOINED_BEFORE = frozenset("与和及同跟较比对")
_QUOTED = re.compile(r"[“「『\"]([^”」』\"\n]{1,400})[”」』\"]")
_QUOTED_OBJECT = re.compile(r"[“「『\"]([^”」』\"\n]{1,40})[”」』\"]")
_OBJECT_RUN = re.compile(r"[0-9A-Za-z\u4e00-\u9fff\-.·×%]+")
_OBJECT_PREFIX = re.compile(r"^(?:任何|任一|相关|有关|关于)的?")
# The object stops at a conjunction or particle; 等 / 和 / 及 inside a word (等级, 和易性, 及时) do not cut it.
_OBJECT_STOP = re.compile(r"的|等(?![级强效厚高距边截代同])|和(?!易)|及(?![时格])|与|或|但|而|也|就|即|都|了|着|且")
# Wording that refers back, qualifies or relates instead of naming a thing that can be looked up.
_NOT_SPECIFIC_START = re.compile(
    r"^(?:对应|相应|可|能|直接|明确|具体|专门|单独|独立|统一|完整|详细|足够|充分|其他|其它|另外|该|此|这|那|"
    r"上述|前述|以上|所述|同类|此类|类似)"
)
_GENERIC_OBJECTS = frozenset((
    "要求", "规定", "说明", "内容", "依据", "做法", "信息", "数据", "资料", "标注", "参数", "取值", "数值",
    "限值", "条款", "条文", "说法", "表述", "交代", "体现", "对应", "关系", "措施", "构造", "位置", "范围",
    "尺寸", "图纸", "图示", "详图", "大样", "平面", "布置", "问题", "冲突", "矛盾", "差异", "出入", "区别",
    # A bare material or category word is on nearly every sheet; "图中未注明钢筋" restates a sheet's default
    # clause rather than claiming the drawings have none.
    "钢筋", "混凝土", "箍筋", "纵筋", "钢材", "构件", "材料", "结构", "配筋", "标高",
))
# Layout wording is how the drawings show a thing, so 某构件平面 / 布置图 is searched as the thing too.
# A 详图 / 大样 / 配筋图 is a drawing of its own: saying it is missing does not say the thing is.
_SHOWN_AS = re.compile(r"(?:平面布置图|平面图|布置图|平面|布置|内容)$")
_HAN = re.compile(r"[\u4e00-\u9fff]")
_TEXT_KEYS = frozenset(("text", "raw_text", "clause_text", "source_text", "title", "sheet_name", "label"))


@dataclass(frozen=True)
class AbsenceClaim:
    """``text`` as written, the object it says is missing, and the drawings it names (empty: all)."""

    text: str
    object: str
    drawings: tuple[str, ...]


def absence_claims(text: str, catalog: Mapping[str, DrawingInfo]) -> list[AbsenceClaim]:
    """The checkable "the drawings have no X" claims in ``text``, in order."""

    text = str(text or "")
    quoted = [match.span() for match in _QUOTED.finditer(text)]
    claims: list[AbsenceClaim] = []
    for match in _CLAIM.finditer(text):
        start = match.start()
        if any(left < start < right for left, right in quoted):
            continue
        before = text[start - 1] if start else ""
        if before in _JOINED_BEFORE:
            continue
        if not match.group("numbers") and _HAN.match(before) and before not in _CLAUSE_LEADS:
            continue
        drawings: tuple[str, ...] = ()
        if match.group("numbers"):
            tokens = re.findall(_NUMBER, match.group("numbers"))
            resolved = [resolve_drawing_id(catalog, token) for token in tokens]
            if not tokens or any(item is None for item in resolved):
                continue
            drawings = tuple(dict.fromkeys(item for item in resolved if item))
        found = _object_after(text, match.end())
        if found is None:
            continue
        thing, end = found
        claims.append(AbsenceClaim(text[start:end][:CLAIM_CHARS], thing, drawings))
    return claims


def _object_after(text: str, position: int) -> tuple[str, int] | None:
    """(object, end of the claim) for the phrase after the verb; None when it names nothing specific."""

    rest = text[position:]
    stripped = rest.lstrip()
    offset = position + len(rest) - len(stripped)
    quoted = _QUOTED_OBJECT.match(stripped)
    if quoted:
        thing, end = quoted.group(1).strip(), offset + quoted.end()
    else:
        run = _OBJECT_RUN.match(stripped)
        if run is None:
            return None
        thing, end = run.group(0), offset + run.end()
        thing = _OBJECT_PREFIX.sub("", thing)
        stop = _OBJECT_STOP.search(thing)
        if stop is not None:
            thing = thing[:stop.start()]
    thing = thing.strip()
    if len(_HAN.findall(thing)) < _MIN_HAN or _NOT_SPECIFIC_START.match(thing) or thing in _GENERIC_OBJECTS:
        return None
    return thing, end


def search_terms(thing: str) -> list[str]:
    """``thing``, then ``thing`` without each trailing way-it-is-shown word while two Han characters remain."""

    terms = [thing]
    while True:
        trimmed = _SHOWN_AS.sub("", terms[-1])
        if trimmed == terms[-1] or len(_HAN.findall(trimmed)) < _MIN_HAN or trimmed in _GENERIC_OBJECTS:
            return terms
        terms.append(trimmed)


def drawing_text_fact(record: Mapping[str, Any]) -> bool:
    """Whether ``record`` was read off a sheet by an approved drawing-side extractor."""

    if str(record.get("record_type") or "") != "GroundFact":
        return False
    origin = record.get("origin")
    if str(getattr(origin, "value", origin) or "") not in BOX_FACT_ORIGINS:
        return False
    if str(record.get("producer") or "").strip() not in approved_drawing_writers():
        return False
    if str(record.get("fact_kind") or "") == CROSS_SHEET_VALUE_KIND:
        return False
    value = record.get("value") if isinstance(record.get("value"), Mapping) else {}
    if str(value.get("publication_status") or "") == "withdrawn":
        return False
    for holder in (value, value.get("payload"), value.get("candidate")):
        if isinstance(holder, Mapping) and holder.get("source_role") not in (None, "drawing"):
            return False
    return fact_drawing_key(record) is not None


def drawing_hits(
    index: Any,
    term: str,
    *,
    project_ref: str | None,
    drawings: Sequence[str],
    catalog: Mapping[str, DrawingInfo],
) -> list[dict[str, Any]] | None:
    """Up to ``HITS_SHOWN`` drawing texts holding ``term`` (on ``drawings`` when given); None when
    the index cannot be searched."""

    search = getattr(index, "search", None)
    loader = getattr(index, "get_many", None)
    if not callable(search) or not callable(loader):
        return None
    writers = approved_drawing_writers()
    hits: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    try:
        for drawing in drawings or (None,):
            rows = search(term, project_ref=project_ref or None, drawing=drawing, substring=True, limit=SEARCH_LIMIT)
            ids = [
                str(row["record_id"]) for row in rows
                if str(row.get("producer") or "") in writers and row.get("fact_kind") != CROSS_SHEET_VALUE_KIND
            ][:RECORDS_LOADED_MAX]
            for start in range(0, len(ids), _LOAD_BATCH):
                for record in loader(ids[start:start + _LOAD_BATCH]):
                    hit = _hit(record, term, catalog) if isinstance(record, Mapping) else None
                    where = (hit["drawing_id"], hit.get("handle") or hit["text"]) if hit else None
                    if where is None or where in seen:
                        continue
                    seen.add(where)
                    hits.append(hit)
                    if len(hits) >= HITS_SHOWN:
                        return hits
    except Exception:
        return None
    return hits


def contradicted_claim(
    finding: Mapping[str, Any],
    *,
    index: Any,
    project_ref: str | None,
    catalog: Mapping[str, DrawingInfo],
) -> dict[str, Any] | None:
    """``{claim, object, hits}`` for the first absence claim in the wording that drawing text
    contradicts; None when there is none or nothing could be checked."""

    if index is None:
        return None
    checked: set[tuple[str, tuple[str, ...]]] = set()
    for name in CLAIM_FIELDS:
        for claim in absence_claims(str(finding.get(name) or ""), catalog):
            if (claim.object, claim.drawings) in checked:
                continue
            checked.add((claim.object, claim.drawings))
            for term in search_terms(claim.object):
                hits = drawing_hits(
                    index, term, project_ref=project_ref, drawings=claim.drawings, catalog=catalog,
                )
                if hits:
                    return {"claim": claim.text, "object": term, "hits": hits}
                if hits is None:
                    return None
    return None


def _hit(record: Mapping[str, Any], term: str, catalog: Mapping[str, DrawingInfo]) -> dict[str, Any] | None:
    if not drawing_text_fact(record):
        return None
    value = record.get("value") if isinstance(record.get("value"), Mapping) else {}
    needle = _fold(term)
    for text, handle in _texts(value):
        shown = " ".join(text.split())
        folded = _fold(shown)
        position = folded.find(needle)
        if position < 0:
            continue
        drawing_id = str(fact_drawing_key(record) or "")
        resolved = resolve_drawing_id(catalog, drawing_id) or drawing_id
        info = catalog.get(resolved)
        hit = {
            "drawing_id": resolved,
            "drawing_number": (info.number if info else "") or None,
            "handle": handle or _first_handle(value),
            "text": _excerpt(shown if len(folded) == len(shown) else folded, position, len(needle)),
        }
        return {key: item for key, item in hit.items() if item}
    return None


def _texts(value: Any, handle: str | None = None, depth: int = 0) -> Iterator[tuple[str, str | None]]:
    """(text, nearest CAD handle) for the literal sheet text kept under ``_TEXT_KEYS``."""

    if depth > 6:
        return
    if isinstance(value, Mapping):
        own = value.get("handle")
        here = own.strip() if isinstance(own, str) and own.strip() else handle
        for key, item in value.items():
            if key in _TEXT_KEYS and isinstance(item, str) and item.strip():
                yield item, here
            elif isinstance(item, (Mapping, list, tuple)):
                yield from _texts(item, here, depth + 1)
    elif isinstance(value, (list, tuple)):
        for item in value[:200]:
            yield from _texts(item, handle, depth + 1)


def _first_handle(value: Any, depth: int = 0) -> str | None:
    if depth > 6:
        return None
    if isinstance(value, Mapping):
        own = value.get("handle")
        if isinstance(own, str) and own.strip():
            return own.strip()
        items = value.values()
    elif isinstance(value, (list, tuple)):
        items = value[:200]
    else:
        return None
    for item in items:
        found = _first_handle(item, depth + 1)
        if found:
            return found
    return None


def _fold(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def _excerpt(text: str, position: int, length: int) -> str:
    if len(text) <= EXCERPT_CHARS:
        return text
    start = max(0, min(position - (EXCERPT_CHARS - length) // 2, len(text) - EXCERPT_CHARS))
    return text[start:start + EXCERPT_CHARS]


__all__ = [
    "ABSENCE_CONTRADICTED",
    "ABSENCE_HINT",
    "AbsenceClaim",
    "absence_claims",
    "contradicted_claim",
    "drawing_hits",
    "drawing_text_fact",
    "search_terms",
]
