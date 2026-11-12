"""The drawings a drawing-reading tool works on: the model names 1 to 5 of them on every call.

A tool that reads drawing data takes a required ``drawing_ids`` array. Each entry is the
catalog's drawing id (``ui.catalog.sheets``, e.g. ``582E3``) or the title-block number of a
drawing (``10/33`` = ``10``/``33`` without padding); both resolve to the drawing id. The tool
answers only from those drawings plus what they explicitly cite (a column mark's schedule
row, the general-notes clause a value was taken from).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, TypeVar

from cdm_ir.capabilities.envelope import (
    HINT_LIMIT,
    clip_summary,
    empty_refs,
    from_executor_payload,
    host_rendered_bytes,
    wrap_empty,
    wrap_error,
    wrap_ok,
    wrap_truncated,
)
from cdm_ir.capabilities.paging import ENVELOPE_ITEM_LIMIT, INLINE_BUDGET
from cdm_ir.ground.index.sqlite_index import drawing_key
from cdm_ir.review.evidence_boxes import DrawingInfo, formal_number_key, formal_number_label, resolve_drawing_id


DRAWING_IDS_FIELD = "drawing_ids"
DRAWING_IDS_MAX = 5
# Drawings named in the unknown-drawing message; the full catalog goes to error.details.
CATALOG_LISTED = 12
# Drawings named in the warning on what the question has on drawings the call did not name.
ELSEWHERE_LISTED = 6
# Calls the next hints give for those drawings (DRAWING_IDS_MAX drawings each); the warning names the rest.
ELSEWHERE_HINTS = 2
# Rendered bytes a page may reach with those hints; the runtime's own warnings need the rest of INLINE_BUDGET.
HINTED_PAGE_BUDGET = INLINE_BUDGET - 2_000
# Arguments that page through one call's answer; a call on other drawings starts at their first page.
PAGING_ARGS = frozenset({"offset", "page"})
# Rendered bytes of a shared page outside its drawings' parts (envelope, summary, warnings),
# and the smallest part a drawing is cut down to before the page goes over budget as it is.
SHARED_PAGE_OVERHEAD = 4_000
SHARED_PAGE_FLOOR = 1_000
DRAWING_IDS_DESCRIPTION = (
    f"要读的图纸，必填，1～{DRAWING_IDS_MAX} 张：写 ui.catalog.sheets 的 drawing_id（如 582E3），"
    "标题栏图号（如 10/33）也认。按问题从目录挑相关的图，看更多图就分批调用；只返回这几张图的内容"
    "（加上它们明确引用的跨图内容）。"
)
MISSING_MESSAGE = (
    f"缺少 drawing_ids：这个工具读图纸数据，调用时必须指明图纸（至少 1 张，每次最多 {DRAWING_IDS_MAX} 张）。"
    "先用 ui.catalog.sheets 看图纸目录、ui.state.get 看用户当前在看的图，按问题挑相关的图再调用。"
)
MISSING_HINT = "先调 ui.catalog.sheets 和 ui.state.get，挑相关图纸的 drawing_id 写进 drawing_ids 再调用。"
TOO_MANY_HINT = f"把图纸分成每批最多 {DRAWING_IDS_MAX} 张，分几次调用。"
UNKNOWN_HINT = "drawing_ids 写 ui.catalog.sheets 返回的 drawing_id（或标题栏图号），不要自拟图号。"

T = TypeVar("T")
R = TypeVar("R")


def drawing_ids_property(description: str = DRAWING_IDS_DESCRIPTION) -> dict[str, Any]:
    return {
        "type": "array",
        "items": {"type": "string", "minLength": 1},
        "minItems": 1,
        "uniqueItems": True,
        "description": description,
    }


def too_many_message(count: int) -> str:
    return f"每次最多 {DRAWING_IDS_MAX} 张图，请分批调用（本次给了 {count} 张）。"


class DrawingScopeError(ValueError):
    """drawing_ids the tool cannot use: missing, more than five, or naming no known drawing."""

    def __init__(self, message: str, *, reason: str, hint: str, **details: Any) -> None:
        super().__init__(message)
        self.reason = reason
        self.hint = hint
        self.details = details


@dataclass(frozen=True)
class DrawingScope:
    """The resolved drawings of one call, in the order the model named them."""

    ids: tuple[str, ...]
    catalog: Mapping[str, DrawingInfo]

    def __contains__(self, drawing: object) -> bool:
        return self.resolve(drawing) is not None

    def resolve(self, token: object) -> str | None:
        """The scope's drawing ``token`` names (id in any case or title-block number), else None."""

        text = str(token or "").removeprefix("drawing:").strip()
        if not text:
            return None
        upper = text.upper()
        for drawing in self.ids:
            if drawing.upper() == upper:
                return drawing
        found = resolve_drawing_id(self.catalog, text)
        if found in self.ids:
            return found
        formal = formal_number_key(text)
        if formal:
            for drawing in self.ids:
                info = self.catalog.get(drawing)
                if info is not None and formal in info.aliases:
                    return drawing
        return None

    def upper(self) -> frozenset[str]:
        return frozenset(drawing.upper() for drawing in self.ids)

    def number(self, drawing: str) -> str:
        info = self.catalog.get(drawing)
        return info.number if info is not None and info.number else ""

    def title(self, drawing: str) -> str:
        info = self.catalog.get(drawing)
        return info.title if info is not None else ""

    def label(self, drawing: str) -> str:
        return self.number(drawing) or drawing

    def labels(self) -> str:
        return "、".join(self.label(drawing) for drawing in self.ids)

    def rows(self) -> list[dict[str, str]]:
        return [
            {
                key: value for key, value in (
                    ("drawing_id", drawing), ("drawing_number", self.number(drawing)), ("title", self.title(drawing)),
                ) if value
            }
            for drawing in self.ids
        ]

    def order(self, drawing: object) -> int:
        found = self.resolve(drawing)
        return self.ids.index(found) if found is not None else len(self.ids)


def catalog_with(
    catalog: Mapping[str, DrawingInfo] | None, extra: Iterable[tuple[str, str, str]] = (),
) -> dict[str, DrawingInfo]:
    """The catalog plus ``(drawing_id, number, title)`` drawings it does not list (from the facts read)."""

    merged = dict(catalog or {})
    for drawing, number, title in extra:
        drawing = str(drawing or "").removeprefix("drawing:").strip()
        if not drawing or drawing in merged or drawing.upper() in {key.upper() for key in merged}:
            continue
        aliases = [drawing.upper()]
        formal = formal_number_key(number)
        if formal:
            aliases.append(formal)
        merged[drawing] = DrawingInfo(
            drawing_id=drawing, title=str(title or ""),
            number=formal_number_label(number) if formal else "", aliases=tuple(aliases),
        )
    return merged


def resolve_drawing_scope(raw: Any, catalog: Mapping[str, DrawingInfo] | None) -> DrawingScope:
    """Resolve ``drawing_ids``; raises :class:`DrawingScopeError` with the Chinese message to return.

    Without any catalog the tokens cannot be checked and are taken as drawing ids.
    """

    catalog = dict(catalog or {})
    if raw is None or (isinstance(raw, (list, tuple)) and not raw):
        raise DrawingScopeError(MISSING_MESSAGE, reason="drawing_ids_missing", hint=MISSING_HINT)
    if not isinstance(raw, (list, tuple)) or not all(isinstance(item, str) and item.strip() for item in raw):
        raise DrawingScopeError(
            "drawing_ids 必须是图号字符串数组，如 [\"582E3\"] 或 [\"10/33\"]。",
            reason="drawing_ids_invalid", hint=MISSING_HINT,
        )
    tokens = list(dict.fromkeys(item.strip() for item in raw))
    if len(tokens) > DRAWING_IDS_MAX:
        raise DrawingScopeError(too_many_message(len(tokens)), reason="drawing_ids_too_many", hint=TOO_MANY_HINT,
                                given=len(tokens), max=DRAWING_IDS_MAX)
    resolved: list[str] = []
    unknown: list[str] = []
    for token in tokens:
        key = drawing_key(token) or token
        found = resolve_drawing_id(catalog, key) if catalog else key
        if found is None:
            unknown.append(token)
        elif found not in resolved:
            resolved.append(found)
    if unknown:
        raise DrawingScopeError(
            unknown_message(unknown, catalog), reason="unknown_drawing", hint=UNKNOWN_HINT,
            unknown=unknown, available_drawings=catalog_listing(catalog),
        )
    return DrawingScope(tuple(resolved), catalog)


def catalog_listing(catalog: Mapping[str, DrawingInfo]) -> list[dict[str, str]]:
    rows = sorted(catalog.values(), key=lambda info: (formal_number_key(info.number) == "", _number_order(info), info.drawing_id))
    return [
        {key: value for key, value in (("drawing_id", info.drawing_id), ("drawing_number", info.number), ("title", info.title)) if value}
        for info in rows
    ]


def _number_order(info: DrawingInfo) -> tuple[int, int]:
    formal = formal_number_key(info.number)
    if not formal:
        return (0, 0)
    current, total = formal.split("/", 1)
    return (int(total), int(current))


def unknown_message(unknown: Sequence[str], catalog: Mapping[str, DrawingInfo]) -> str:
    named = "、".join(f"「{token}」" for token in unknown)
    if not catalog:
        return f"不认识图号{named}，本项目的图纸目录读不到。"
    listing = catalog_listing(catalog)
    first = listing[0]
    example = f"（如 {first['drawing_id']}" + (f"，或标题栏图号 {first['drawing_number']}）" if first.get("drawing_number") else "）")
    shown = "；".join(
        f"{row['drawing_id']}" + (f"={row['drawing_number']}" if row.get("drawing_number") else "")
        + (f" {row['title']}" if row.get("title") else "")
        for row in listing[:CATALOG_LISTED]
    )
    more = f"……共 {len(listing)} 张，完整目录见 ui.catalog.sheets" if len(listing) > CATALOG_LISTED else ""
    return f"不认识图号{named}。图号写 ui.catalog.sheets 里的 drawing_id{example}。本项目图纸：{shown}{more}。"


def elsewhere_warning(found: Mapping[str, int], catalog: Mapping[str, DrawingInfo] | None, *, what: str) -> str:
    """One sentence on what the call's question has on drawings it did not name (drawing → how
    many): how many, on which drawings (title-block number and title, at most
    ``ELSEWHERE_LISTED``), and that naming them lists it; "" when there is nothing."""

    found = {drawing: count for drawing, count in found.items() if drawing and count > 0}
    total = sum(found.values())
    if not total:
        return ""
    catalog = dict(catalog or {})

    def info(drawing: str) -> DrawingInfo:
        known = catalog.get(drawing) or catalog.get(str(resolve_drawing_id(catalog, drawing) or ""))
        return known if known is not None else DrawingInfo(drawing_id=drawing)

    drawings = sorted(
        found,
        key=lambda drawing: (formal_number_key(info(drawing).number) == "", _number_order(info(drawing)), drawing),
    )
    places = "、".join(
        (info(drawing).number or drawing) + (f"《{info(drawing).title}》" if info(drawing).title else "")
        for drawing in drawings[:ELSEWHERE_LISTED]
    )
    more = "等" if len(drawings) > ELSEWHERE_LISTED else ""
    return (
        f"另有 {total} 条{what}因不在所给图纸上未列出（在 {places}{more}），"
        f"需要时把这些图传进来再查（每次最多 {DRAWING_IDS_MAX} 张）。"
    )


def elsewhere_hints(
    found: Mapping[str, int],
    catalog: Mapping[str, DrawingInfo] | None,
    *,
    tool: str,
    args: Mapping[str, Any],
    what: str,
) -> list[dict[str, Any]]:
    """The calls that list what :func:`elsewhere_warning` counts: ``tool`` again with the call's
    own ``args`` (paging dropped, also inside ``filters``) and ``drawing_ids`` those drawings by
    their catalog ids, the drawings with the most first, DRAWING_IDS_MAX a call and at most
    ELSEWHERE_HINTS calls; [] when there is nothing."""

    found = {drawing: count for drawing, count in found.items() if drawing and count > 0}
    if not found:
        return []
    catalog = dict(catalog or {})

    def canonical(drawing: str) -> str:
        return str(resolve_drawing_id(catalog, drawing) or drawing) if catalog else drawing

    def order(drawing: str) -> tuple[int, bool, tuple[int, int], str]:
        info = catalog.get(canonical(drawing)) or DrawingInfo(drawing_id=drawing)
        return (-found[drawing], formal_number_key(info.number) == "", _number_order(info), drawing)

    def label(drawing: str) -> str:
        info = catalog.get(canonical(drawing))
        return (info.number if info is not None and info.number else drawing) + f"（{found[drawing]} 条）"

    base = {key: value for key, value in args.items() if key not in PAGING_ARGS and key != DRAWING_IDS_FIELD}
    if isinstance(base.get("filters"), Mapping):
        base["filters"] = {key: value for key, value in base["filters"].items() if key not in PAGING_ARGS}
        if not base["filters"]:
            del base["filters"]
    drawings = sorted(found, key=order)
    hints: list[dict[str, Any]] = []
    for start in range(0, min(len(drawings), DRAWING_IDS_MAX * ELSEWHERE_HINTS), DRAWING_IDS_MAX):
        batch = drawings[start:start + DRAWING_IDS_MAX]
        hints.append({
            "tool": tool,
            "why": f"{what}还在{'、'.join(label(drawing) for drawing in batch)}：同样参数、drawing_ids 换这几张再调一次",
            "args": {**base, DRAWING_IDS_FIELD: list(dict.fromkeys(canonical(drawing) for drawing in batch))},
        })
    return hints


def prepend_hints(envelope: dict[str, Any], hints: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """``envelope`` with ``hints`` before its own next hints, HINT_LIMIT in all, as many of them as keep
    it within HINTED_PAGE_BUDGET (the warning still names the drawings of those left out)."""

    own = list(envelope.get("next_hints") or ())
    for count in range(min(len(hints), HINT_LIMIT), 0, -1):
        envelope["next_hints"] = [dict(hint) for hint in (*hints[:count], *own)][:HINT_LIMIT]
        if host_rendered_bytes(envelope) <= HINTED_PAGE_BUDGET:
            return envelope
    if hints:
        envelope["next_hints"] = own
    return envelope


def scope_error(capability_id: str, error: DrawingScopeError) -> dict[str, Any]:
    return wrap_error(
        capability_id, "invalid_args", str(error),
        recovery_hint=error.hint,
        details={"reason": error.reason, **error.details},
    )


def drawing_ids_schema_message(raw: str) -> str | None:
    """The Chinese message for a JSON-schema failure on ``drawing_ids``; None for other failures."""

    text = str(raw or "")
    if "'drawing_ids' is a required property" in text:
        return MISSING_MESSAGE
    if "drawing_ids" not in text or "Additional properties are not allowed" in text:
        return None
    if "maxItems" in text or "is too long" in text:
        return f"每次最多 {DRAWING_IDS_MAX} 张图，请分批调用。"
    if "minItems" in text or "should be non-empty" in text or "is too short" in text:
        return MISSING_MESSAGE
    if "uniqueItems" in text or "non-unique" in text:
        return "drawing_ids 里有重复的图号，每张图写一次。"
    return "drawing_ids 必须是图号字符串数组，如 [\"582E3\"] 或 [\"10/33\"]。"


class ScopedPort:
    """A sheet-entity port with only ``drawings`` behind it (``drawing_ids``); the rest is the
    port's own. Readers keying their caches on ``drawing_ids`` keep a scoped set apart."""

    def __init__(self, port: Any, drawings: Iterable[str]) -> None:
        self._port = port
        self._drawings = frozenset(str(drawing).upper() for drawing in drawings)

    def drawing_ids(self) -> tuple[str, ...]:
        return tuple(drawing for drawing in self._port.drawing_ids() if str(drawing).upper() in self._drawings)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._port, name)


def per_drawing(
    capability_id: str,
    executor: Callable[[Mapping[str, Any], Any], dict[str, Any]],
    catalog_of: Callable[[], Mapping[str, DrawingInfo] | None],
    *,
    unless: Sequence[str] = ("fact_refs",),
    parallel: bool = False,
) -> Callable[[Mapping[str, Any], Any], dict[str, Any]]:
    """``executor`` (one drawing a call, ``drawing_id``, paged by ``page`` / ``limit``) taking
    ``drawing_ids``: one call per named drawing. Several drawings share one page
    (``shared_page``): each reads ``limit`` split between them, keeps its own page cursor and gets
    an equal part of the page's bytes. A call giving one of ``unless`` (fact refs pin their
    drawings) needs none. Concurrent only when ``parallel``: most such tools write Ground."""

    def execute(parameters: Mapping[str, Any], context: Any) -> dict[str, Any]:
        rest = {key: value for key, value in dict(parameters or {}).items() if key not in (DRAWING_IDS_FIELD, "drawing_id")}
        raw = dict(parameters or {}).get(DRAWING_IDS_FIELD)
        if raw is None and any(rest.get(key) for key in unless):
            return executor(rest, context)
        try:
            scope = resolve_drawing_scope(raw, catalog_of())
        except DrawingScopeError as error:
            return scope_error(capability_id, error)
        if len(scope.ids) == 1:
            return executor({**rest, "drawing_id": scope.ids[0]}, context)
        limit = max(1, min(_whole(rest.get("limit"), ENVELOPE_ITEM_LIMIT), ENVELOPE_ITEM_LIMIT // len(scope.ids)))

        def one(drawing: str) -> dict[str, Any]:
            arguments = {**rest, "drawing_id": drawing, "limit": limit}
            return from_executor_payload(capability_id, executor(arguments, context), arguments=arguments)

        pages = in_parallel(one, list(scope.ids)) if parallel else [one(drawing) for drawing in scope.ids]
        return shared_page(capability_id, scope, pages, limit=limit)

    for name in ("capability_id", "enabled", "read_only", "deterministic"):
        if hasattr(executor, name):
            setattr(execute, name, getattr(executor, name))
    return execute


def grouped_pages(
    capability_id: str, scope: DrawingScope, pages: Sequence[Mapping[str, Any]], *, items_key: str = "items",
) -> dict[str, Any]:
    """One envelope for several drawings' pages: ``data.groups`` holds each page's data with its
    drawing, status, summary and next hints in the order the drawings were named;
    ``data[items_key]`` all items in that order. A warning every page gives is listed once as it
    is; one only some pages give names their drawing numbers. The envelope's next hints are the
    pages' own, those that do not turn a page first."""

    if all(page.get("status") == "error" for page in pages):
        return dict(pages[0])
    groups: list[dict[str, Any]] = []
    items: list[Any] = []
    warned: dict[str, list[str]] = {}
    facts: list[str] = []
    hinted: dict[str, dict[str, Any]] = {}
    total = returned = 0
    more = False
    for drawing, page in zip(scope.ids, pages):
        data = dict(page.get("data") or {}) if isinstance(page.get("data"), Mapping) else {}
        page_items = data.pop(items_key, None)
        page_hints = [dict(hint) for hint in page.get("next_hints") or () if isinstance(hint, Mapping)]
        group: dict[str, Any] = {
            "drawing_id": drawing, "drawing_number": scope.number(drawing), "title": scope.title(drawing),
            "status": page.get("status"), "summary": page.get("summary"), **data,
        }
        if isinstance(page_items, list):
            items.extend(page_items)
            group["returned"] = len(page_items)
        if isinstance(page.get("error"), Mapping):
            group["error"] = page["error"].get("message")
        if page_hints:
            group["next_hints"] = page_hints
        for hint in page_hints:
            hinted.setdefault(json.dumps(hint, ensure_ascii=False, sort_keys=True, default=str), hint)
        groups.append({key: value for key, value in group.items() if value not in (None, "")})
        for text in page.get("warnings") or ():
            if scope.label(drawing) not in warned.setdefault(text, []):
                warned[text].append(scope.label(drawing))
        facts.extend(str(ref) for ref in (page.get("refs") or {}).get("facts") or ())
        counts = page.get("counts") or {}
        total += int(counts.get("total") or 0)
        returned += int(counts.get("returned") or 0)
        more = more or page.get("status") == "truncated"
    warnings = merged_warnings(warned, len(pages))
    summary = clip_summary(f"{len(groups)} 张图分组返回：" + "；".join(
        _group_summary(scope, drawing, page.get("summary")) for drawing, page in zip(scope.ids, pages)
    ))
    data = {DRAWING_IDS_FIELD: list(scope.ids), "groups": groups, items_key: items}
    refs = empty_refs()
    refs["facts"] = list(dict.fromkeys(facts))
    hints = sorted(hinted.values(), key=lambda hint: isinstance(hint.get("args"), Mapping) and "page" in hint["args"]) or None
    if not items and not returned:
        return wrap_empty(capability_id, summary, data, total=total, refs=refs, warnings=warnings, next_hints=hints)
    if more:
        return wrap_truncated(
            capability_id, summary, data, counts={"total": total, "returned": returned}, refs=refs, warnings=warnings,
            next_hints=hints,
        )
    return wrap_ok(
        capability_id, summary, data, counts={"total": total, "returned": returned, "truncated": False},
        refs=refs, warnings=warnings, next_hints=hints,
    )


def _group_summary(scope: DrawingScope, drawing: str, summary: Any) -> str:
    """A page's summary after its drawing's label, unless the summary already opens with the drawing."""

    text = str(summary or "").strip()
    label = scope.label(drawing)
    if any(token and text.upper().startswith(token.upper()) for token in (label, drawing)):
        return text
    return f"{label} {text}".strip()


def shared_page(
    capability_id: str, scope: DrawingScope, pages: Sequence[Mapping[str, Any]], *, limit: int,
) -> dict[str, Any]:
    """Several drawings' pages (envelopes, ``limit`` items each at most) as one page held to
    INLINE_BUDGET: each drawing gets an equal part of the bytes, a page over its part keeps the
    items that fit and says so. Every group whose drawing has more to read carries ``more``, the
    call that reads it; a warning names those drawings."""

    pages = [_without_cut_flag(page) for page in pages]
    budget = (INLINE_BUDGET - SHARED_PAGE_OVERHEAD) // len(pages)
    while True:
        fitted = [_fit_page(page, budget) for page in pages]
        result = grouped_pages(capability_id, scope, [page for page, _shown in fitted])
        _note_more(result, scope, pages, fitted, limit)
        if host_rendered_bytes(result) <= INLINE_BUDGET or budget < SHARED_PAGE_FLOOR:
            return result
        budget = budget * 4 // 5


def _whole(value: Any, default: int) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else default


def _without_cut_flag(page: Mapping[str, Any]) -> dict[str, Any]:
    warnings = [text for text in page.get("warnings") or () if text != "result_size_truncated"]
    return {**page, "warnings": warnings}


def _items_of(page: Mapping[str, Any]) -> list[Any]:
    data = page.get("data")
    items = data.get("items") if isinstance(data, Mapping) else None
    return items if isinstance(items, list) else []


def _fit_page(page: dict[str, Any], budget: int) -> tuple[dict[str, Any], int | None]:
    """``page`` cut to the most leading items within ``budget`` rendered bytes, with how many it
    kept; ``None`` when it fits whole."""

    items = _items_of(page)
    if not items or host_rendered_bytes(page) <= budget:
        return page, None
    low, high = 0, len(items) - 1
    while low < high:
        middle = (low + high + 1) // 2
        if host_rendered_bytes(_with_items(page, items[:middle])) <= budget:
            low = middle
        else:
            high = middle - 1
    return _with_items(page, items[:low]), low


def _with_items(page: dict[str, Any], kept: list[Any]) -> dict[str, Any]:
    data = {**page["data"], "items": kept}
    refs = dict(page.get("refs") or {})
    if all(isinstance(item, Mapping) and item.get("fact_ref") for item in _items_of(page)):
        cited = {str(item["fact_ref"]) for item in kept}
        refs["facts"] = [ref for ref in refs.get("facts") or () if str(ref) in cited]
        if isinstance(data.get("emitted_fact_refs"), list):
            data["emitted_fact_refs"] = [ref for ref in data["emitted_fact_refs"] if str(ref) in cited]
    counts = {**(page.get("counts") or {}), "returned": len(kept), "truncated": True}
    return {**page, "status": "truncated", "data": data, "refs": refs, "counts": counts}


def _note_more(
    result: dict[str, Any],
    scope: DrawingScope,
    pages: Sequence[Mapping[str, Any]],
    fitted: Sequence[tuple[Mapping[str, Any], int | None]],
    limit: int,
) -> None:
    data = result.get("data")
    groups = data.get("groups") if isinstance(data, Mapping) else None
    if not isinstance(groups, list) or len(groups) != len(pages):
        return
    cut: list[str] = []
    paged: list[str] = []
    for drawing, group, page, (_fitted, shown) in zip(scope.ids, groups, pages, fitted):
        cursor = page.get("page") if isinstance(page.get("page"), Mapping) else {}
        number = _whole(cursor.get("page"), 1)
        call = f'drawing_ids=["{drawing}"]'
        if shown is not None:
            group["shown"] = shown
            group["more"] = (
                f"本页 {len(_items_of(page))} 条按字节预算只列出前 {shown} 条；"
                f"看全本页单独调用：{call}，page={number}，limit={limit}"
            )
            cut.append(scope.label(drawing))
        elif cursor.get("next"):
            group["more"] = f"还有下一页：{call}，page={cursor['next']}，limit={limit}"
            paged.append(scope.label(drawing))
    notes = list(result.get("warnings") or ())
    if cut:
        notes.append(
            f"drawing_page_cut：{'、'.join(cut)} 本页超出按图分配的字节预算，只列出了前几条（见该组 shown 与 more）；"
            "按该组 more 单独调用这张图可看全本页。"
        )
    if paged:
        notes.append(
            f"drawing_more_pages：{'、'.join(paged)} 还有下一页（几张图同页时每张图每页最多 {limit} 条）；"
            "按该组 more 翻页，或 drawing_ids 同本次、page 加 1 再调。"
        )
    result["warnings"] = notes


_WARNING_CODE = re.compile(r"[a-z][a-z0-9_]*：")


def merged_warnings(warned: Mapping[str, Sequence[str]], pages: int) -> list[str]:
    """Each warning once: as it is when every one of ``pages`` gave it, otherwise naming the
    drawings that did, after the warning's code when it starts with one."""

    merged: list[str] = []
    for text, labels in warned.items():
        if len(labels) == pages:
            merged.append(text)
            continue
        named = "、".join(labels)
        code = _WARNING_CODE.match(text)
        merged.append(f"{code.group(0)}{named}：{text[code.end():]}" if code else f"{named}：{text}")
    return merged


def in_parallel(work: Callable[[T], R], items: Sequence[T]) -> list[R]:
    """``work`` over ``items`` (at most five), concurrently when there are several; results in order."""

    if len(items) <= 1:
        return [work(item) for item in items]
    with ThreadPoolExecutor(max_workers=min(DRAWING_IDS_MAX, len(items)), thread_name_prefix="drawing-scope") as pool:
        return list(pool.map(work, items))


__all__ = [
    "CATALOG_LISTED",
    "DRAWING_IDS_DESCRIPTION",
    "DRAWING_IDS_FIELD",
    "DRAWING_IDS_MAX",
    "DrawingScope",
    "DrawingScopeError",
    "MISSING_HINT",
    "MISSING_MESSAGE",
    "ScopedPort",
    "TOO_MANY_HINT",
    "UNKNOWN_HINT",
    "catalog_listing",
    "catalog_with",
    "drawing_ids_property",
    "drawing_ids_schema_message",
    "elsewhere_hints",
    "elsewhere_warning",
    "grouped_pages",
    "in_parallel",
    "merged_warnings",
    "per_drawing",
    "prepend_hints",
    "resolve_drawing_scope",
    "scope_error",
    "too_many_message",
    "unknown_message",
]
