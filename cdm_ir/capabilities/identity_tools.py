"""Ground-native identity extractors: annotation object-end and 平法梁注写."""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any

from cdm_ir.bindings.span_supports import parse_mark_span_text
from cdm_ir.capabilities.cad_entity import cad_entity_key, handle_from_ref
from cdm_ir.capabilities.intake_tools import _append_facts, _context_scope, _port_revision_hash
from cdm_ir.capabilities.paging import ENVELOPE_ITEM_LIMIT, clamp_page_limit
from cdm_ir.kernel.contracts import stable_id
from cdm_ir.spatial.annotation_kinds import is_pairable_kind

AWAITING_OPENING_SYMBOL = "awaiting_opening_symbol"


DRAWING_FACT_INPUT_KEYS = ("drawing_id", "fact_refs")


def page_args(parameters: Mapping[str, Any]) -> tuple[int, int]:
    """page and requested limit; paginate_items serves at most ENVELOPE_ITEM_LIMIT."""

    try:
        page = int(parameters.get("page") or 1)
    except (TypeError, ValueError):
        page = 1
    try:
        limit = int(parameters.get("limit") or ENVELOPE_ITEM_LIMIT)
    except (TypeError, ValueError):
        limit = ENVELOPE_ITEM_LIMIT
    if page < 1:
        page = 1
    return page, max(1, limit)


def paginate_items(
    items: Sequence[Mapping[str, Any]], page: int, limit: int
) -> dict[str, Any]:
    """One envelope page: visible slice, visible refs only, cursor when more.

    Facts are always written in full; only the LLM-visible window is sliced.
    ``emitted_fact_refs`` must match the visible slice — returning all refs
    (hundreds on a real sheet) trips the envelope size gate. A limit over
    ENVELOPE_ITEM_LIMIT is served at the cap with a warning.
    """

    more = page * min(limit, ENVELOPE_ITEM_LIMIT) < len(items)
    limit, warnings = clamp_page_limit(
        limit, ENVELOPE_ITEM_LIMIT, more=f"继续翻页请用 page = {page + 1}。" if more else "",
    )
    start = (page - 1) * limit
    chunk = [dict(item) for item in items[start:start + limit]]
    payload: dict[str, Any] = {
        "items": chunk,
        "page": page,
        "limit": limit,
        "total_count": len(items),
        "emitted_fact_refs": [
            str(item["fact_ref"]) for item in chunk if item.get("fact_ref")
        ],
        "warnings": warnings,
    }
    if more:
        payload["next_page"] = page + 1
        payload["warnings"].append("result_size_truncated")
    return payload


def _normalize_drawing_id(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    folded = raw.casefold()
    if folded in {"unknown", "none", "null", "nil", "?"}:
        return ""
    if (
        ":" in raw
        or "/" in raw
        or "@" in raw
        or folded.startswith("ground.")
        or folded.startswith("fact:")
        or folded.startswith("project")
    ):
        return ""
    return raw
MARK_HEAD_RE = re.compile(r"(WKL|KZL|JZL|JLL|KL|LL|XL|L)(\d+)([a-wyz](?![a-z\d]))?", re.IGNORECASE)
SECTION_RE = re.compile(r"(\d{2,4})\s*[xX×]\s*(\d{2,4})")
IN_SITU_RE = re.compile(r"^[TB][:：]")
CHINESE_RE = re.compile(r"[\u4e00-\u9fff]")
REBAR_FEATURE_RE = re.compile(r"%%13[0-9]|[\ue530-\ue537\x84]|@\d|^[TB][:：]")
MAX_TEXT_LENGTH = 40
MAX_CHINESE_CHARS = 4


def identity_executors(intake_port: Any | None = None) -> dict[str, Any]:
    from cdm_ir.capabilities.intake_tools import NullIntakeCatalogPort

    port = intake_port if intake_port is not None else NullIntakeCatalogPort()
    return {
        "extract.annotation_object_end": make_annotation_object_end_executor(port),
        "extract.pingfa_beam_mark": make_pingfa_beam_mark_executor(port),
    }


def make_annotation_object_end_executor(intake_port: Any):
    def execute_annotation_object_end(
        parameters: Mapping[str, Any], context: Any
    ) -> dict[str, Any]:
        available = bool(getattr(intake_port, "available", True))
        if not available:
            return {
                "emitted_fact_refs": [],
                "warnings": ["compiler_catalog_unavailable"],
                "count": 0,
                "paired_count": 0,
                "unpaired_count": 0,
                "labels": [],
                "items": [],
                "reason_counts": {},
            }
        writer = getattr(context, "writer", None)
        if writer is None:
            raise RuntimeError("Ground writer is absent for extract.annotation_object_end")
        drawing_filter = _normalize_drawing_id(parameters.get("drawing_id"))
        rows_fn = getattr(intake_port, "annotation_rows", None)
        rows = list(rows_fn() or []) if callable(rows_fn) else []
        scope = _context_scope(context)
        revision_hash = _port_revision_hash(intake_port)
        pending: list[dict[str, Any]] = []
        items: list[dict[str, Any]] = []
        reasons: Counter[str] = Counter()
        paired = 0
        unpaired = 0
        for drawing, annotation in _iter_annotations(rows):
            if drawing_filter and drawing != drawing_filter:
                continue
            card = _annotation_card(annotation, drawing)
            reasons[card["reason"] or card["status"]] += 1
            if card["status"] == "paired":
                paired += 1
            elif card["status"] != AWAITING_OPENING_SYMBOL:
                unpaired += 1
            pending.append({
                "stable_key": stable_id(
                    "ground.annotation-group",
                    scope.project_ref,
                    drawing,
                    card["annotation_id"],
                ),
                "scope": scope,
                "fact_kind": "annotation_group",
                "value": card,
                "source_revision_hash": revision_hash,
                "input_refs": tuple(
                    ref for ref in (card.get("source_ref"),) if ref
                ),
                "unit": "mm",
            })
            items.append({
                "annotation_id": card["annotation_id"],
                "drawing_id": drawing,
                "status": card["status"],
                "reason": card.get("reason"),
                "value": card.get("value"),
                "cad_entity": card.get("cad_entity"),
                "unit": "mm",
            })
        written = _append_facts(writer, context, pending)
        for item, (ref, _reused) in zip(items, written):
            item["fact_ref"] = ref
        items.sort(
            key=lambda item: (
                str(item.get("drawing_id") or ""),
                str(item.get("annotation_id") or ""),
            )
        )
        page, limit = page_args(parameters)
        pager = paginate_items(items, page, limit)
        result = {
            "emitted_fact_refs": pager["emitted_fact_refs"],
            "warnings": pager["warnings"],
            "count": len(items),
            "total_count": pager["total_count"],
            "page": pager["page"],
            "limit": pager["limit"],
            "paired_count": paired,
            "unpaired_count": unpaired,
            "labels": [str(item.get("value") or "") for item in items[:20] if item.get("value")],
            "items": pager["items"],
            "reason_counts": dict(sorted(reasons.items())),
            "unit": "mm",
        }
        if "next_page" in pager:
            result["next_page"] = pager["next_page"]
        return result

    execute_annotation_object_end.capability_id = "extract.annotation_object_end"
    execute_annotation_object_end.enabled = True
    return execute_annotation_object_end


def make_pingfa_beam_mark_executor(intake_port: Any):
    def execute_pingfa_beam_mark(
        parameters: Mapping[str, Any], context: Any
    ) -> dict[str, Any]:
        available = bool(getattr(intake_port, "available", True))
        if not available:
            return {
                "emitted_fact_refs": [],
                "warnings": ["compiler_catalog_unavailable"],
                "count": 0,
                "parsed_count": 0,
                "unresolved_count": 0,
                "labels": [],
                "items": [],
                "reason_counts": {},
            }
        writer = getattr(context, "writer", None)
        if writer is None:
            raise RuntimeError("Ground writer is absent for extract.pingfa_beam_mark")
        drawing_filter = _normalize_drawing_id(parameters.get("drawing_id"))
        candidates = collect_beam_mark_candidates(intake_port, drawing_id=drawing_filter)
        table_rows = collect_beam_table_rows(intake_port, drawing_id=drawing_filter)
        in_tables = {
            (row["drawing_id"], handle)
            for row in table_rows
            for handle in (row["mark_handle"], *(cell[1] for cell in row["cells"].values()))
        }
        scope = _context_scope(context)
        revision_hash = _port_revision_hash(intake_port)
        pending: list[dict[str, Any]] = []
        items: list[dict[str, Any]] = []
        reasons: Counter[str] = Counter()
        parsed = 0
        unresolved = 0
        for row in table_rows:
            candidates.append(_table_candidate(row))
        for candidate in candidates:
            if "table_row" not in candidate and (candidate["sheet"], _entity_handle(candidate.get("cad_entity"))) in in_tables:
                reasons["read_as_table_row"] += 1
                continue
            record = parse_pingfa_beam_mark(candidate["lines"])
            if "table_row" in candidate:
                record = _table_record(candidate["table_row"], record)
            reasons[str(record.get("reason") or record.get("state") or "parsed")] += 1
            if record.get("state") == "parsed":
                parsed += 1
            else:
                unresolved += 1
            value = {
                **record,
                "candidate_id": candidate["candidate_id"],
                "drawing_id": candidate["sheet"],
                "source_text": candidate["source_text"],
                "placement": record.get("placement"),
                "cad_entity": candidate.get("cad_entity"),
            }
            if "table_row" in candidate:
                value["table"] = _table_value(candidate["table_row"])
            pending.append({
                "stable_key": stable_id(
                    "ground.pingfa-mark",
                    scope.project_ref,
                    candidate["sheet"],
                    candidate["candidate_id"],
                ),
                "scope": scope,
                "fact_kind": "pingfa_mark",
                "value": value,
                "source_revision_hash": revision_hash,
                "input_refs": tuple(candidate.get("evidence_refs") or ()),
                "unit": "mm",
            })
            items.append({
                "mark": record.get("mark"),
                "drawing_id": candidate["sheet"],
                "span_count": record.get("span_count"),
                "section_mm": record.get("section_mm"),
                "placement": record.get("placement"),
                "state": record.get("state"),
                "reason": record.get("reason"),
                "cad_entity": candidate.get("cad_entity"),
                **({"cells": {name: cell for name, (cell, _) in candidate["table_row"]["cells"].items()}}
                   if "table_row" in candidate else {}),
                "unit": "mm",
            })
        written = _append_facts(writer, context, pending)
        for item, (ref, _reused) in zip(items, written):
            item["fact_ref"] = ref
        items.sort(
            key=lambda item: (
                item.get("state") != "parsed",
                str(item.get("mark") or ""),
                str(item.get("drawing_id") or ""),
            )
        )
        labels = [
            str(item["mark"])
            for item in items
            if item.get("mark") and item.get("state") == "parsed"
        ]
        page, limit = page_args(parameters)
        pager = paginate_items(items, page, limit)
        result = {
            "emitted_fact_refs": pager["emitted_fact_refs"],
            "warnings": pager["warnings"],
            "count": len(items),
            "total_count": pager["total_count"],
            "page": pager["page"],
            "limit": pager["limit"],
            "parsed_count": parsed,
            "unresolved_count": unresolved,
            "labels": labels[:40],
            "items": pager["items"],
            "reason_counts": dict(sorted(reasons.items())),
            "unit": "mm",
        }
        if "next_page" in pager:
            result["next_page"] = pager["next_page"]
        return result

    execute_pingfa_beam_mark.capability_id = "extract.pingfa_beam_mark"
    execute_pingfa_beam_mark.enabled = True
    return execute_pingfa_beam_mark


def _annotation_card(annotation: Mapping[str, Any], drawing: str) -> dict[str, Any]:
    companion = annotation.get("companion")
    object_end = annotation.get("object_end")
    text_end = annotation.get("text_end")
    kind = str(annotation.get("kind") or "")
    status = str(annotation.get("status") or "")
    if status == AWAITING_OPENING_SYMBOL:
        bound = AWAITING_OPENING_SYMBOL
        reason = AWAITING_OPENING_SYMBOL
    elif companion is not None or object_end is not None:
        bound = "paired"
        reason = "object_end" if object_end is not None else "companion_path"
    elif not is_pairable_kind(kind):
        bound = "unbound"
        reason = "not_pairable_kind"
    else:
        bound = "unbound"
        reason = "no_indicator_path"
    handle = handle_from_ref(
        annotation.get("cad_object_ref") or annotation.get("source_record_id")
    )
    if handle is None and isinstance(companion, Mapping):
        handle = handle_from_ref(companion.get("handle") or companion.get("source_record_id"))
    annotation_id = str(annotation.get("annotation_id") or "")
    return {
        "annotation_id": annotation_id,
        "drawing_id": drawing,
        "value": annotation.get("value"),
        "kind": kind,
        "status": bound,
        "reason": reason,
        "object_end": list(object_end) if isinstance(object_end, Sequence) else None,
        "text_end": list(text_end) if isinstance(text_end, Sequence) else None,
        "bbox": list(annotation["bbox"]) if isinstance(annotation.get("bbox"), Sequence) else None,
        "cad_entity": cad_entity_key(drawing, handle),
        "source_ref": str(annotation.get("source_record_id") or ""),
        "basis": annotation.get("basis"),
    }


def _iter_annotations(
    rows: Sequence[Mapping[str, Any]],
) -> list[tuple[str, Mapping[str, Any]]]:
    found: list[tuple[str, Mapping[str, Any]]] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        drawing = str(row.get("drawing_number") or row.get("drawing_id") or "").strip()
        nested = row.get("annotations")
        if isinstance(nested, Sequence) and not isinstance(nested, (str, bytes)):
            for item in nested:
                if isinstance(item, Mapping):
                    found.append((drawing, item))
            continue
        if row.get("annotation_id") or row.get("kind") or row.get("value"):
            found.append((drawing, row))
    return found


def collect_beam_mark_candidates(
    port: Any, *, drawing_id: str = ""
) -> list[dict[str, Any]]:
    rebar_fn = getattr(port, "rebar_notation_rows", None)
    rebar_rows = list(rebar_fn() or []) if callable(rebar_fn) else []
    if rebar_rows:
        return _candidates_from_rebar_rows(rebar_rows, drawing_id=drawing_id)
    rows_fn = getattr(port, "annotation_rows", None)
    rows = list(rows_fn() or []) if callable(rows_fn) else []
    candidates: list[dict[str, Any]] = []
    for sheet, group in _iter_annotations(rows):
        if drawing_id and sheet != drawing_id:
            continue
        lines = _candidate_lines(group)
        if not lines:
            continue
        if not any(_is_beam_annotation_text(line["text"]) for line in lines):
            continue
        annotation_id = str(group.get("annotation_id") or "")
        handle = handle_from_ref(
            group.get("cad_object_ref") or group.get("source_record_id")
        )
        candidates.append({
            "candidate_id": annotation_id or f"pingfa:{sheet}:{lines[0]['text']}",
            "sheet": sheet,
            "lines": [line["text"] for line in lines],
            "source_text": " | ".join(line["text"] for line in lines),
            "evidence_refs": [
                ref for line in lines for ref in line["evidence_refs"] if ref
            ],
            "cad_entity": cad_entity_key(sheet, handle),
        })
    candidates.sort(key=lambda item: (item["sheet"], item["candidate_id"]))
    return candidates


def collect_beam_table_rows(port: Any, *, drawing_id: str = "") -> list[dict[str, Any]]:
    """Rows of beam tables (梁配筋补充表) on ``drawing_id``, read from the sheet itself; none
    without a drawing or a compiler root."""

    root = getattr(port, "root", None)
    if not drawing_id or root is None:
        return []
    from cdm_ir.capabilities.sheet_entities import CompilerSheetEntityPort
    from cdm_ir.disciplines.structure.extractors.readers import SheetNotFound, load_sheet
    from cdm_ir.disciplines.structure.extractors.readers.beam_table import read_beam_tables

    try:
        sheet = load_sheet(CompilerSheetEntityPort(root), drawing_id)
    except SheetNotFound:
        return []
    return [
        {"drawing_id": row.drawing_id, "mark": row.mark, "mark_handle": row.mark_handle, "cells": dict(row.cells),
         "section_mm": row.section_mm, "title": row.title, "title_handle": row.title_handle}
        for row in read_beam_tables(sheet)
    ]


def _entity_handle(cad_entity: Any) -> str:
    return str(cad_entity or "").rsplit(":", 1)[-1].rsplit("/", 1)[-1].upper()


def _table_candidate(row: Mapping[str, Any]) -> dict[str, Any]:
    texts = [row["mark"], *(value for value, _ in row["cells"].values())]
    return {
        "candidate_id": f"pingfa-table:{row['drawing_id']}:{row['mark_handle']}",
        "sheet": row["drawing_id"],
        "lines": [row["mark"]],
        "source_text": " | ".join(texts),
        "evidence_refs": [],
        "cad_entity": cad_entity_key(row["drawing_id"], row["mark_handle"]),
        "table_row": row,
    }


def _table_record(row: Mapping[str, Any], record: Mapping[str, Any]) -> dict[str, Any]:
    return {
        **record,
        "section_mm": list(row["section_mm"]) if row["section_mm"] else None,
        "placement": "supplementary_table",
    }


def _table_value(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "title": row["title"],
        "title_handle": row["title_handle"],
        "cells": {name: {"value": value, "handle": handle} for name, (value, handle) in row["cells"].items()},
    }


def _candidates_from_rebar_rows(
    rows: Sequence[Mapping[str, Any]], *, drawing_id: str = ""
) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        sheet = str(row.get("sheet") or row.get("drawing_id") or "").strip()
        if drawing_id and sheet != drawing_id:
            continue
        lines: list[str] = []
        evidence: list[str] = []
        handle = None
        for item in row.get("lines") or ():
            if isinstance(item, Mapping):
                text = str(item.get("text") or item.get("display_text") or "").strip()
                if text:
                    lines.append(text)
                evidence.extend(
                    str(ref) for ref in (item.get("evidence_refs") or ()) if ref
                )
                if handle is None:
                    handle = handle_from_ref(
                        item.get("line_id") or (item.get("evidence_refs") or [None])[0]
                    )
            elif str(item).strip():
                lines.append(str(item).strip())
        if not lines:
            continue
        candidate_id = str(
            row.get("candidate_id") or row.get("annotation_id") or f"pingfa:{sheet}:{lines[0]}"
        )
        candidates.append({
            "candidate_id": candidate_id,
            "sheet": sheet,
            "lines": lines,
            "source_text": " | ".join(lines),
            "evidence_refs": evidence,
            "cad_entity": cad_entity_key(sheet, handle),
            "expected_role": row.get("expected_role"),
        })
    candidates.sort(key=lambda item: (item["sheet"], item["candidate_id"]))
    return candidates


def _candidate_lines(group: Mapping[str, Any]) -> list[dict[str, Any]]:
    lines: list[dict[str, Any]] = []
    raw_lines = group.get("lines") or ()
    if not raw_lines:
        text = str(group.get("value") or "").strip()
        if text:
            raw_lines = [{"value": text, "raw_value": text, **group}]
    for item in raw_lines:
        if not isinstance(item, Mapping):
            continue
        text = str(item.get("raw_value") or item.get("value") or "").strip()
        if not text:
            continue
        evidence = []
        source_id = item.get("source_record_id") or group.get("source_record_id")
        if source_id:
            evidence.append(str(source_id))
        lines.append({"text": text, "evidence_refs": evidence})
    return lines


def _is_beam_annotation_text(text: str) -> bool:
    cleaned = unicodedata.normalize("NFKC", str(text or "")).strip()
    if not cleaned or len(cleaned) > MAX_TEXT_LENGTH:
        return False
    if len(CHINESE_RE.findall(cleaned)) > MAX_CHINESE_CHARS:
        return False
    if MARK_HEAD_RE.search(cleaned) or SECTION_RE.search(cleaned) or REBAR_FEATURE_RE.search(cleaned):
        return True
    return IN_SITU_RE.match(cleaned) is not None


def parse_pingfa_beam_mark(lines: Sequence[str]) -> dict[str, Any]:
    """Deterministic 22G101 beam-mark parse. No LLM. Digit check on numbers."""

    raw = [unicodedata.normalize("NFKC", str(item or "")).strip() for item in lines]
    raw = [item for item in raw if item]
    joined = " ".join(raw)
    if not joined:
        return _unresolved("empty_text")
    span = parse_mark_span_text(joined)
    mark = None
    member_kind = None
    span_count = None
    cantilever = None
    if span:
        mark = span["mark"]
        member_kind = span["member_kind"]
        span_count = span["span_count"]
        cantilever = span["cantilever"]
    else:
        matched = MARK_HEAD_RE.search(joined)
        if matched:
            member_kind = matched.group(1).upper()
            mark = f"{member_kind}{matched.group(2)}{matched.group(3) or ''}"
    section = None
    found_section = SECTION_RE.search(joined)
    if found_section:
        section = [int(found_section.group(1)), int(found_section.group(2))]
    in_situ = any(IN_SITU_RE.match(item) for item in raw)
    if in_situ:
        placement = "in_situ"
    elif mark and (span_count is not None or section is not None or len(raw) > 1):
        placement = "concentrated"
    elif mark:
        placement = "mark_only"
    else:
        placement = "unresolved"
    if not mark:
        return _unresolved("no_beam_mark", source_text=joined)
    digits = re.findall(r"\d+", joined)
    if span_count is not None and str(span_count) not in digits:
        return _unresolved("digit_mismatch", mark=mark, source_text=joined)
    if section and (str(section[0]) not in digits or str(section[1]) not in digits):
        return _unresolved("digit_mismatch", mark=mark, source_text=joined)
    return {
        "state": "parsed",
        "reason": None,
        "mark": mark,
        "member_kind": member_kind,
        "span_count": span_count,
        "cantilever": cantilever,
        "section_mm": section,
        "placement": placement,
        "source_text": joined,
    }


def _unresolved(reason: str, **extra: Any) -> dict[str, Any]:
    payload = {
        "state": "unresolved",
        "reason": reason,
        "mark": extra.get("mark"),
        "member_kind": None,
        "span_count": None,
        "cantilever": None,
        "section_mm": None,
        "placement": "unresolved",
        "source_text": extra.get("source_text"),
    }
    return payload


__all__ = [
    "collect_beam_mark_candidates",
    "identity_executors",
    "make_annotation_object_end_executor",
    "make_pingfa_beam_mark_executor",
    "page_args",
    "paginate_items",
    "parse_pingfa_beam_mark",
]
