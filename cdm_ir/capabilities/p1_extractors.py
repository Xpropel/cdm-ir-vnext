"""P1 Ground extractors: storey elevation, column schedule, section index."""

from __future__ import annotations

import json
import re
import unicodedata
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from cdm_ir.capabilities.cad_entity import cad_entity_key, handle_from_ref
from cdm_ir.capabilities.identity_tools import (
    ENVELOPE_ITEM_LIMIT,
    _normalize_drawing_id,
    page_args,
    paginate_items,
)
from cdm_ir.capabilities.intake_tools import _append_facts, _context_scope, _port_revision_hash
from cdm_ir.extractors.common.index_crossref import (
    SECTION_MARK_RE,
    parse_target_drawing,
)
from cdm_ir.ground.idempotency import same_write_payload
from cdm_ir.ground.models import GroundFact
from cdm_ir.kernel.contracts import stable_id
from cdm_ir.observations.storey_elevation import RULE_ID as STOREY_ELEVATION_RULE

SECTION_TITLE_RE = re.compile(r"(\d{1,2}-\d{1,2})\s*剖面")
CHINESE_INT = {
    "一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
    "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
}
VALUE_TOL = 1e-6
SECTION_DETAIL_SOURCE = "section_detail"
# Pages of extract.column_extractor read for one call; 100 x 40 rows is far above any project.
SECTION_DETAIL_PAGES_MAX = 100
_SECTION_DETAIL_FIELDS = {"section_mm": "section", "elevation": "elevation_range", "drawing": "drawing_id"}
# Notes about the reading carry over; notes about its page, its limit or its own writes do not.
_SECTION_DETAIL_DROPPED_WARNINGS = ("retracted：", "not_refreshed：本页", "page ", "limit ")
SCHEDULE_ROW_HELD_WARNING = (
    "schedule_row_held：{count} 行在 Ground 的当前修订由 extract.column_extractor 写入，本工具不改写，"
    "这些行不带 fact_ref；要引用请调 extract.column_extractor（result_kind=schedule_rows）。"
)


def p1_executors(
    intake_port: Any | None = None,
    *,
    section_rows: Any | None = None,
) -> dict[str, Any]:
    from cdm_ir.capabilities.intake_tools import NullIntakeCatalogPort

    port = intake_port if intake_port is not None else NullIntakeCatalogPort()
    return {
        "extract.storey_elevation_system": make_storey_elevation_executor(port),
        "extract.column_schedule_table": make_column_schedule_executor(port, section_rows=section_rows),
        "extract.door_window_schedule_extractor": make_door_window_schedule_executor(port),
        "extract.section_index_reconcile": make_section_index_executor(port),
    }


def make_storey_elevation_executor(intake_port: Any):
    def execute_storey_elevation_system(
        parameters: Mapping[str, Any], context: Any
    ) -> dict[str, Any]:
        del parameters
        if not bool(getattr(intake_port, "available", True)):
            return _empty_storey("compiler_catalog_unavailable")
        writer = getattr(context, "writer", None)
        if writer is None:
            raise RuntimeError("Ground writer is absent for extract.storey_elevation_system")
        assembled = assemble_storey_elevation(intake_port)
        scope = _context_scope(context)
        revision_hash = _port_revision_hash(intake_port)
        pending: list[dict[str, Any]] = []
        for evidence in assembled["evidences"]:
            pending.append({
                "stable_key": stable_id(
                    "ground.storey-height-evidence",
                    scope.project_ref,
                    evidence["side"],
                    evidence["kind"],
                    evidence["storey_label"],
                    evidence["quantity"],
                    evidence.get("drawing_id") or "",
                    _value_key(evidence.get("value_m")),
                ),
                "scope": scope,
                "fact_kind": "storey_height_evidence",
                "value": evidence,
                "source_revision_hash": revision_hash,
                "input_refs": tuple(evidence.get("evidence_refs") or ()),
                "unit": "m",
            })
        for item in assembled["discrepancies"]:
            pending.append({
                "stable_key": stable_id(
                    "ground.storey-discrepancy",
                    scope.project_ref,
                    item["storey_label"],
                    item["quantity"],
                    item["left"]["side"],
                    item["right"]["side"],
                    _value_key(item["left"].get("value_m")),
                    _value_key(item["right"].get("value_m")),
                ),
                "scope": scope,
                "fact_kind": "storey_discrepancy",
                "value": item,
                "source_revision_hash": revision_hash,
                "input_refs": tuple(item.get("evidence_refs") or ()),
                "unit": "m",
            })
        summary = {
            "rule_id": STOREY_ELEVATION_RULE,
            "sides": assembled["sides"],
            "discrepancies": assembled["discrepancies"],
            "elevation_marks": assembled["elevation_marks"],
            "sheet_links": assembled["sheet_links"],
            "adjudicated": False,
        }
        pending.append({
            "stable_key": stable_id(
                "ground.vertical-system",
                scope.project_ref,
                "storey_elevation_system",
            ),
            "scope": scope,
            "fact_kind": "vertical_system",
            "value": summary,
            "source_revision_hash": revision_hash,
            "input_refs": (),
            "unit": "m",
        })
        written = _append_facts(writer, context, pending)
        items = list(assembled["sides"]["architecture"]) + list(assembled["sides"]["structure"])
        visible = items[:ENVELOPE_ITEM_LIMIT]
        labels = [
            f"{row['side']}:{row['storey_label']}={row.get('height_m')}"
            for row in items
            if row.get("height_m") is not None
        ]
        warnings = ["result_size_truncated"] if len(items) > ENVELOPE_ITEM_LIMIT else []
        return {
            "emitted_fact_refs": [ref for ref, _reused in written],
            "warnings": warnings,
            "count": len(items),
            "discrepancy_count": len(assembled["discrepancies"]),
            "labels": labels[:40],
            "items": visible,
            "sides": assembled["sides"],
            "discrepancies": assembled["discrepancies"],
            "elevation_marks": assembled["elevation_marks"],
            "unit": "m",
        }

    execute_storey_elevation_system.capability_id = "extract.storey_elevation_system"
    execute_storey_elevation_system.enabled = True
    return execute_storey_elevation_system


def make_column_schedule_executor(intake_port: Any, *, section_rows: Any | None = None):
    """Row-style column schedules (列表式柱表) from the compiler's table cells.

    ``section_rows`` is the ``extract.column_extractor`` executor. When the row-style harvest
    finds no row at all, the rows that tool reads from section-detail schedules (截面大样式)
    are listed instead (``section_detail_schedule``); they share its ``schedule_row`` keys, so
    this tool writes none of them and cites only that tool's own Ground revisions. A row-style
    row whose key that tool already holds in Ground is not rewritten either.
    """

    def execute_column_schedule_table(
        parameters: Mapping[str, Any], context: Any
    ) -> dict[str, Any]:
        if not bool(getattr(intake_port, "available", True)):
            return _empty_schedule("compiler_catalog_unavailable")
        writer = getattr(context, "writer", None)
        if writer is None:
            raise RuntimeError("Ground writer is absent for extract.column_schedule_table")
        drawing_filter = _normalize_drawing_id(parameters.get("drawing_id"))
        harvested = harvest_column_schedule_rows(intake_port, drawing_id=drawing_filter)
        if section_rows is not None and not harvested["rows"] and not harvested["unresolved"]:
            listed = section_detail_schedule(section_rows, parameters, context, writer)
            if listed is not None:
                return listed
        coverage = column_mark_coverage(intake_port, harvested["rows"])
        scope = _context_scope(context)
        revision_hash = _port_revision_hash(intake_port)
        pending: list[dict[str, Any]] = []
        items: list[dict[str, Any]] = []
        reasons: Counter[str] = Counter()
        parsed = 0
        unresolved = 0
        for row in harvested["rows"]:
            reasons["identity_row"] += 1
            parsed += 1
            value = {
                **row,
                "state": "parsed",
                "reason": None,
            }
            pending.append({
                "stable_key": stable_id(
                    "ground.schedule-row",
                    scope.project_ref,
                    row.get("drawing_id") or "",
                    row["mark"],
                    row.get("elevation_range") or "",
                ),
                "scope": scope,
                "fact_kind": "schedule_row",
                "value": value,
                "source_revision_hash": revision_hash,
                "input_refs": tuple(row.get("evidence_refs") or ()),
                "unit": "mm",
            })
            items.append({
                "mark": row["mark"],
                "section": row.get("section"),
                "elevation_range": row.get("elevation_range"),
                "rebar_text": row.get("rebar_text"),
                "drawing_id": row.get("drawing_id"),
                "state": "parsed",
                "reason": None,
                "cad_entity": row.get("cad_entity"),
                "unit": "mm",
            })
        for row in harvested["unresolved"]:
            reason = str(row.get("reason") or "unresolved")
            reasons[reason] += 1
            unresolved += 1
            pending.append({
                "stable_key": stable_id(
                    "ground.schedule-row-unresolved",
                    scope.project_ref,
                    row.get("drawing_id") or "",
                    row.get("mark") or "",
                    reason,
                    row.get("elevation_range") or "",
                ),
                "scope": scope,
                "fact_kind": "schedule_row",
                "value": {**row, "state": "unresolved"},
                "source_revision_hash": revision_hash,
                "input_refs": tuple(row.get("evidence_refs") or ()),
                "unit": "mm",
            })
            items.append({
                "mark": row.get("mark"),
                "section": row.get("section"),
                "elevation_range": row.get("elevation_range"),
                "state": "unresolved",
                "reason": reason,
                "drawing_id": row.get("drawing_id"),
                "unit": "mm",
            })
        held = _held_by_column_extractor(writer, pending)
        written = iter(_append_facts(writer, context, [spec for index, spec in enumerate(pending) if index not in held]))
        for index, item in enumerate(items):
            if index not in held:
                item["fact_ref"] = next(written)[0]
        items.sort(
            key=lambda item: (
                item.get("state") != "parsed",
                str(item.get("mark") or ""),
                str(item.get("elevation_range") or ""),
            )
        )
        labels = [str(item["mark"]) for item in items if item.get("mark") and item.get("state") == "parsed"]
        page, limit = page_args(parameters)
        pager = paginate_items(items, page, limit)
        result = {
            "emitted_fact_refs": pager["emitted_fact_refs"],
            "warnings": [*([SCHEDULE_ROW_HELD_WARNING.format(count=len(held))] if held else []), *pager["warnings"]],
            "count": len(items),
            "total_count": pager["total_count"],
            "page": pager["page"],
            "limit": pager["limit"],
            "parsed_count": parsed,
            "unresolved_count": unresolved,
            "identity_row_count": parsed,
            "labels": labels[:40],
            "items": pager["items"],
            "reason_counts": dict(sorted(reasons.items())),
            "coverage": coverage,
            "unit": "mm",
        }
        if "next_page" in pager:
            result["next_page"] = pager["next_page"]
        return result

    execute_column_schedule_table.capability_id = "extract.column_schedule_table"
    execute_column_schedule_table.enabled = True
    return execute_column_schedule_table


def make_door_window_schedule_executor(intake_port: Any):
    def execute_door_window_schedule_extractor(
        parameters: Mapping[str, Any], context: Any
    ) -> dict[str, Any]:
        if not bool(getattr(intake_port, "available", True)):
            return _empty_schedule("compiler_catalog_unavailable")
        writer = getattr(context, "writer", None)
        if writer is None:
            raise RuntimeError(
                "Ground writer is absent for extract.door_window_schedule_extractor"
            )
        drawing_filter = _normalize_drawing_id(parameters.get("drawing_id"))
        harvested = harvest_door_window_schedule_rows(
            intake_port, drawing_id=drawing_filter
        )
        scope = _context_scope(context)
        revision_hash = _port_revision_hash(intake_port)
        pending: list[dict[str, Any]] = []
        items: list[dict[str, Any]] = []
        reasons: Counter[str] = Counter()
        parsed = 0
        for row in harvested["rows"]:
            reasons["identity_row"] += 1
            parsed += 1
            value = {**row, "state": "parsed", "reason": None}
            pending.append({
                "stable_key": stable_id(
                    "ground.schedule-row",
                    scope.project_ref,
                    row.get("drawing_id") or "",
                    row["mark"],
                    row.get("section") or "",
                ),
                "scope": scope,
                "fact_kind": "schedule_row",
                "value": value,
                "source_revision_hash": revision_hash,
                "input_refs": tuple(row.get("evidence_refs") or ()),
                "unit": "mm",
            })
            items.append({
                "mark": row["mark"],
                "section": row.get("section"),
                "width_mm": row.get("width_mm"),
                "height_mm": row.get("height_mm"),
                "quantity": row.get("quantity"),
                "drawing_id": row.get("drawing_id"),
                "state": "parsed",
                "reason": None,
                "cad_entity": row.get("cad_entity"),
                "unit": "mm",
            })
        written = _append_facts(writer, context, pending)
        for item, (ref, _reused) in zip(items, written):
            item["fact_ref"] = ref
        items.sort(key=lambda item: (str(item.get("drawing_id") or ""), str(item.get("mark") or "")))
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
            "unresolved_count": 0,
            "identity_row_count": parsed,
            "labels": labels[:40],
            "items": pager["items"],
            "reason_counts": dict(sorted(reasons.items())),
            "unit": "mm",
        }
        if "next_page" in pager:
            result["next_page"] = pager["next_page"]
        return result

    execute_door_window_schedule_extractor.capability_id = (
        "extract.door_window_schedule_extractor"
    )
    execute_door_window_schedule_extractor.enabled = True
    return execute_door_window_schedule_extractor


def make_section_index_executor(intake_port: Any):
    def execute_section_index_reconcile(
        parameters: Mapping[str, Any], context: Any
    ) -> dict[str, Any]:
        if not bool(getattr(intake_port, "available", True)):
            return _empty_index("compiler_catalog_unavailable")
        writer = getattr(context, "writer", None)
        if writer is None:
            raise RuntimeError("Ground writer is absent for extract.section_index_reconcile")
        drawing_filter = _normalize_drawing_id(parameters.get("drawing_id"))
        reconciled = reconcile_section_index(intake_port, drawing_id=drawing_filter)
        scope = _context_scope(context)
        revision_hash = _port_revision_hash(intake_port)
        pending: list[dict[str, Any]] = []
        items: list[dict[str, Any]] = []
        for link in reconciled["links"]:
            pending.append({
                "stable_key": stable_id(
                    "ground.index-link",
                    scope.project_ref,
                    link.get("source_drawing") or "",
                    link.get("bubble_id") or link.get("mark") or "",
                    link.get("occurrence_id") or "",
                ),
                "scope": scope,
                "fact_kind": "index_link",
                "value": link,
                "source_revision_hash": revision_hash,
                "input_refs": tuple(link.get("evidence_refs") or ()),
                "unit": "mm",
            })
            items.append({
                "mark": link.get("mark"),
                "drawing_id": link.get("source_drawing"),
                "status": link.get("status"),
                "reason": link.get("reason"),
                "target_drawing": link.get("target_drawing"),
                "discipline": link.get("discipline"),
                "cad_entity": link.get("cad_entity"),
                "unit": "mm",
            })
        written = _append_facts(writer, context, pending)
        for item, (ref, _reused) in zip(items, written):
            item["fact_ref"] = ref
        items.sort(
            key=lambda item: (
                item.get("status") == "unresolved",
                str(item.get("discipline") or ""),
                str(item.get("drawing_id") or ""),
                str(item.get("mark") or ""),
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
            "bound_count": reconciled["bound_count"],
            "unbound_count": reconciled["unbound_count"],
            "labels": [
                str(item["mark"])
                for item in items
                if item.get("mark") and item.get("status") != "unresolved"
            ][:40],
            "items": pager["items"],
            "reason_counts": reconciled["reason_counts"],
            "discipline_counts": reconciled["discipline_counts"],
            "excluded_counts": reconciled["excluded_counts"],
            "unit": "mm",
        }
        if "next_page" in pager:
            result["next_page"] = pager["next_page"]
        return result

    execute_section_index_reconcile.capability_id = "extract.section_index_reconcile"
    execute_section_index_reconcile.enabled = True
    return execute_section_index_reconcile


def assemble_storey_elevation(port: Any) -> dict[str, Any]:
    """Both sides stay as evidence. Conflicts are discrepancies, never averaged."""

    evidences: list[dict[str, Any]] = []
    for pack in _storey_payloads(port):
        evidences.extend(_evidences_from_payload(pack))
    evidences = _dedupe_evidences(evidences)
    discrepancies = _discrepancies_from(evidences)
    sides = {
        "architecture": _side_rows(evidences, "architecture"),
        "structure": _side_rows(evidences, "structure"),
    }
    return {
        "evidences": evidences,
        "discrepancies": discrepancies,
        "sides": sides,
        "elevation_marks": _elevation_marks(port),
        "sheet_links": _sheet_links(port),
    }


def harvest_column_schedule_rows(
    port: Any, *, drawing_id: str = ""
) -> dict[str, Any]:
    from cdm_ir.disciplines.structure.extractors.schedule_row import harvest_column_schedule

    tables = _table_rows(port)
    if drawing_id:
        tables = [
            row for row in tables
            if str(row.get("drawing_number") or row.get("drawing_id") or "") == drawing_id
        ]
    raw = harvest_column_schedule(tables)
    rows: list[dict[str, Any]] = []
    for item in raw.get("rows") or ():
        drawing = _row_drawing(item, tables)
        handle = None
        for ref in item.get("evidence_refs") or ():
            handle = handle_from_ref(ref)
            if handle:
                break
        rows.append({
            "kind": "column_schedule_row",
            "mark": str(item.get("column_mark") or "").strip(),
            "section": item.get("section_text"),
            "elevation_range": item.get("elevation_range_text"),
            "rebar_text": list(item.get("quoted_text") or ()),
            "drawing_id": drawing,
            "evidence_refs": list(item.get("evidence_refs") or ()),
            "cad_entity": cad_entity_key(drawing, handle),
            "copied_to_plan": False,
        })
    unresolved = []
    for item in raw.get("unresolved") or ():
        unresolved.append({
            "mark": item.get("column_mark"),
            "elevation_range": item.get("elevation_range_text"),
            "section": item.get("section_text"),
            "reason": item.get("reason") or "unresolved",
            "drawing_id": drawing_id,
            "evidence_refs": list(item.get("evidence_refs") or ()),
        })
    rows.sort(key=lambda row: (str(row.get("mark") or ""), str(row.get("elevation_range") or "")))
    return {"rows": rows, "unresolved": unresolved}


def harvest_door_window_schedule_rows(
    port: Any, *, drawing_id: str = ""
) -> dict[str, Any]:
    """Project compiler door/window schedule observations; do not invent marks."""

    loader = getattr(port, "door_window_schedule_rows", None)
    pages = list(loader() or []) if callable(loader) else []
    rows: list[dict[str, Any]] = []
    for page in pages:
        if not isinstance(page, Mapping):
            continue
        drawing = str(page.get("drawing_number") or page.get("drawing_id") or "")
        if drawing_id and drawing != drawing_id:
            continue
        candidates = page.get("candidates") or ()
        if isinstance(page.get("mark"), str) and not candidates:
            candidates = (page,)
        for candidate in candidates:
            if not isinstance(candidate, Mapping):
                continue
            identity = (
                candidate.get("identity")
                if isinstance(candidate.get("identity"), Mapping)
                else {}
            )
            mark = str(candidate.get("mark") or identity.get("mark") or "").strip()
            if not mark:
                continue
            width = identity.get("width_mm")
            height = identity.get("height_mm")
            handle = None
            for ref in (
                candidate.get("source_record_id"),
                identity.get("source_record_id"),
                *(candidate.get("evidence_refs") or ()),
                *(identity.get("evidence_refs") or ()),
            ):
                handle = handle_from_ref(ref)
                if handle:
                    break
            rows.append({
                "kind": "door_window_schedule_row",
                "mark": mark,
                "width_mm": width,
                "height_mm": height,
                "section": _mm_section(width, height),
                "quantity": identity.get("quantity"),
                "fire_rating": identity.get("fire_rating"),
                "drawing_id": drawing,
                "evidence_refs": list(
                    candidate.get("evidence_refs") or identity.get("evidence_refs") or ()
                ),
                "cad_entity": cad_entity_key(drawing, handle),
                "copied_to_plan": False,
            })
    rows.sort(key=lambda row: (str(row.get("drawing_id") or ""), str(row.get("mark") or "")))
    return {"rows": rows, "unresolved": []}


def _mm_section(width: Any, height: Any) -> str | None:
    if width is None or height is None:
        return None
    return f"{_mm_text(width)}x{_mm_text(height)}"


def _mm_text(value: Any) -> str:
    number = float(value)
    if number.is_integer():
        return str(int(number))
    return str(value)


def column_mark_coverage(port: Any, schedule_rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Plan column marks found in the schedule, over every page with column candidates.

    ``schedule_drawings`` are the sheets the schedule rows came from; ``plan_drawings`` the
    pages whose candidates were counted.
    """

    schedule_marks = sorted({
        str(row.get("mark") or "")
        for row in schedule_rows
        if row.get("mark")
    })
    schedule_drawings = sorted({
        str(row.get("drawing_id") or "")
        for row in schedule_rows
        if row.get("drawing_id")
    })
    plan_drawings: list[str] = []
    plan_n = 0
    with_mark = 0
    unlabeled = 0
    plan_marks: Counter[str] = Counter()
    for page in _column_page_rows(port):
        candidates = [item for item in page.get("candidates") or () if isinstance(item, Mapping)]
        if not candidates:
            continue
        drawing = str(page.get("drawing_number") or page.get("drawing_id") or "")
        if drawing and drawing not in plan_drawings:
            plan_drawings.append(drawing)
        for candidate in candidates:
            plan_n += 1
            mark = _candidate_mark(candidate)
            if mark:
                with_mark += 1
                plan_marks[mark] += 1
            else:
                unlabeled += 1
    covered = sum(1 for mark in plan_marks if mark in schedule_marks)
    return {
        "schedule_drawings": schedule_drawings,
        "plan_drawings": plan_drawings,
        "plan_columns": plan_n,
        "with_mark": with_mark,
        "unlabeled": unlabeled,
        "schedule_marks": schedule_marks,
        "plan_marks_in_schedule": covered,
        "copied_to_plan": False,
    }


def _held_by_column_extractor(writer: Any, pending: Sequence[Mapping[str, Any]]) -> set[int]:
    """Indexes of staged rows whose key's current Ground revision is extract.column_extractor's.

    Both tools key a schedule row by drawing, mark and elevation text; writing such a key here
    too would have the two tools take turns adding revisions of one row.
    """

    from cdm_ir.capabilities.column_slab_tools import COLUMN_EXTRACTOR_ID

    latest = getattr(writer, "latest_fact", None)
    if not callable(latest):
        return set()
    return {
        index for index, spec in enumerate(pending)
        if getattr(latest(str(spec["stable_key"])), "producer", None) == COLUMN_EXTRACTOR_ID
    }


def section_detail_schedule(
    section_rows: Any,
    parameters: Mapping[str, Any],
    context: Any,
    writer: Any,
) -> dict[str, Any] | None:
    """Every schedule row ``extract.column_extractor`` reads, served as one page of this tool;
    None when it reads none or cannot run (no sheet port, unknown drawing).

    Nothing is written. A row carries a fact_ref only when Ground already holds the column
    extractor's revision of exactly what was read (``_CitingWriter``).
    """

    from cdm_ir.capabilities.column_slab_tools import CAPABILITY_VERSION, COLUMN_EXTRACTOR_ID

    producer = str(getattr(section_rows, "capability_id", "") or COLUMN_EXTRACTOR_ID)
    citing = _CitingContext(context, _CitingWriter(writer, producer))
    drawing = str(parameters.get("drawing_id") or "").strip()
    if not drawing:  # the column extractor reads named drawings only
        return None
    query: dict[str, Any] = {"result_kind": "schedule_rows", "limit": ENVELOPE_ITEM_LIMIT, "drawing_ids": [drawing]}
    cards: list[Mapping[str, Any]] = []
    notes: list[str] = []
    for number in range(1, SECTION_DETAIL_PAGES_MAX + 1):
        envelope = section_rows({**query, "page": number}, citing)
        if not isinstance(envelope, Mapping) or envelope.get("status") not in ("ok", "truncated"):
            break
        cards.extend(card for card in (envelope.get("data") or {}).get("items") or () if isinstance(card, Mapping))
        notes.extend(
            str(text) for text in envelope.get("warnings") or ()
            if not str(text).startswith(_SECTION_DETAIL_DROPPED_WARNINGS)
        )
        if not (envelope.get("page") or {}).get("next"):
            break
    if not cards:
        return None
    items = [_section_detail_item(card) for card in cards]
    states = Counter(str(item.get("state") or "parsed") for item in items)
    rows_by_drawing = Counter(str(item.get("drawing_id") or "") for item in items)
    page, limit = page_args(parameters)
    pager = paginate_items(items, page, limit)
    result: dict[str, Any] = {
        "source": SECTION_DETAIL_SOURCE,
        "producer": producer,
        "producer_version": CAPABILITY_VERSION,
        "emitted_fact_refs": pager["emitted_fact_refs"],
        "warnings": [*dict.fromkeys(notes), *pager["warnings"]],
        "count": len(items),
        "total_count": pager["total_count"],
        "page": pager["page"],
        "limit": pager["limit"],
        "parsed_count": states["parsed"],
        "unresolved_count": states["unresolved"],
        "identity_row_count": len(items),
        "labels": list(dict.fromkeys(str(item["mark"]) for item in items if item.get("mark")))[:40],
        "items": pager["items"],
        "reason_counts": {state: count for state, count in sorted(states.items()) if state != "parsed"},
        "coverage": {
            "source": SECTION_DETAIL_SOURCE,
            "schedule_drawings": [drawing_id for drawing_id in rows_by_drawing if drawing_id],
            "rows_by_drawing": {drawing_id: count for drawing_id, count in rows_by_drawing.items() if drawing_id},
            "copied_to_plan": False,
        },
        "unit": "mm",
    }
    if drawing:
        result["drawing_id"] = drawing
    if "next_page" in pager:
        result["next_page"] = pager["next_page"]
    return result


def _section_detail_item(card: Mapping[str, Any]) -> dict[str, Any]:
    item = {_SECTION_DETAIL_FIELDS.get(key, key): value for key, value in card.items()}
    item.setdefault("state", "parsed")
    item["unit"] = "mm"
    return item


class _CitingWriter:
    """The call's Ground writer, read-only.

    A staged ``schedule_row`` gets the ref of its current Ground revision when that revision
    is ``producer``'s and says exactly what was staged; any other staged fact gets no ref.
    Nothing is appended.
    """

    def __init__(self, writer: Any, producer: str) -> None:
        self._writer = writer
        self._producer = producer

    def latest_fact(self, stable_key: str) -> Any:
        return self._writer.latest_fact(stable_key)

    def facts_of_kind(self, fact_kind: str) -> list[Any]:
        return self._writer.facts_of_kind(fact_kind)

    def fact_batch(self, *, context: Any = None) -> "_CitingWriter":
        del context
        return self

    def add(self, **payload: Any) -> tuple[str, bool]:
        if payload.get("fact_kind") != "schedule_row":
            return "", False
        latest = self._writer.latest_fact(str(payload.get("stable_key") or ""))
        if latest is None or latest.producer != self._producer:
            return "", False
        try:
            staged = GroundFact(
                **payload,
                producer=latest.producer,
                producer_version=latest.producer_version,
                origin=latest.origin,
                revision=latest.revision,
                supersedes_refs=latest.supersedes_refs,
            )
        except (TypeError, ValueError):
            return "", False
        current = latest.to_record()
        if not same_write_payload(current, staged.to_record()):
            return "", False
        return str(current["record_id"]), True

    def commit(self) -> None:
        return None


class _CitingContext:
    """The call's context with a ``_CitingWriter`` in place of its writer."""

    def __init__(self, context: Any, writer: _CitingWriter) -> None:
        self._context = context
        self.writer = writer

    def __getattr__(self, name: str) -> Any:
        return getattr(self._context, name)


def reconcile_section_index(port: Any, *, drawing_id: str = "") -> dict[str, Any]:
    pages = {
        str(item.get("drawing_number") or "").strip().upper(): item
        for item in _sheet_number_rows(port)
        if str(item.get("drawing_number") or "").strip()
    }
    bubbles = list(_index_bubbles(port))
    if drawing_id:
        bubbles = [
            item for item in bubbles
            if str(item.get("drawing_number") or item.get("drawing_id") or "") == drawing_id
        ]
    axis_circles = _axis_label_circles(port, bubbles)
    excluded = Counter("axis_label_circle" for bubble in bubbles if _bubble_place(bubble) in axis_circles)
    bubbles = [bubble for bubble in bubbles if _bubble_place(bubble) not in axis_circles]
    links: list[dict[str, Any]] = []
    reasons: Counter[str] = Counter()
    discipline_counts: dict[str, dict[str, int]] = {}
    for bubble in bubbles:
        link = _reconcile_one(bubble, pages, bubbles)
        reasons[str(link["reason"])] += 1
        discipline = str(link.get("discipline") or "unknown")
        bucket = discipline_counts.setdefault(
            discipline, {"published": 0, "bound": 0, "unbound": 0}
        )
        bucket["published"] += 1
        if link["status"] == "unresolved":
            bucket["unbound"] += 1
        else:
            bucket["bound"] += 1
        links.append(link)
    bound = sum(1 for item in links if item["status"] != "unresolved")
    unbound = len(links) - bound
    if bound + unbound != len(links):
        raise RuntimeError("section_index_reconcile conservation failed")
    return {
        "links": links,
        "bound_count": bound,
        "unbound_count": unbound,
        "reason_counts": dict(sorted(reasons.items())),
        "discipline_counts": discipline_counts,
        "excluded_counts": dict(sorted(excluded.items())),
    }


AXIS_LABEL_ROLES = frozenset({"axis", "axis_annotation"})


def _bubble_place(bubble: Mapping[str, Any]) -> tuple[str, str]:
    drawing = str(bubble.get("drawing_number") or bubble.get("drawing_id") or "").strip()
    return drawing, str(handle_from_ref(bubble.get("source_record_id")) or "").upper()


def _axis_label_circles(port: Any, bubbles: Sequence[Mapping[str, Any]]) -> set[tuple[str, str]]:
    """Bubbles that are axis-number circles, read from the sheet itself: the circle is on an axis
    layer, or its mark is an axis label drawn at the circle's place (a double axis circle such as
    ``2`` over ``10`` on one axis line). Without a compiler root nothing is excluded."""

    root = getattr(port, "root", None)
    if root is None or not bubbles:
        return set()
    from cdm_ir.capabilities.sheet_entities import CompilerSheetEntityPort
    from cdm_ir.disciplines.structure.extractors.readers import SheetNotFound, load_sheet, split_subviews

    sheets = CompilerSheetEntityPort(root)
    found: set[tuple[str, str]] = set()
    by_drawing: dict[str, list[Mapping[str, Any]]] = {}
    for bubble in bubbles:
        by_drawing.setdefault(_bubble_place(bubble)[0], []).append(bubble)
    for drawing, items in by_drawing.items():
        try:
            sheet = load_sheet(sheets, drawing)
        except SheetNotFound:
            continue
        axes = [axis for view in split_subviews(sheet) for axis in view.axes if axis.label]
        for bubble in items:
            key = _bubble_place(bubble)
            entity = sheet.entity(key[1])
            if entity is None:
                continue
            if entity.role in AXIS_LABEL_ROLES:
                found.add(key)
                continue
            if entity.kind != "circle" or entity.radius is None:
                continue
            center, mark = entity.center, str(bubble.get("mark") or "").strip()
            if any(
                axis.label == mark
                and abs((center[0] if axis.orientation == "vertical" else center[1]) - axis.coord) <= entity.radius
                for axis in axes
            ):
                found.add(key)
    return found


def _reconcile_one(
    bubble: Mapping[str, Any],
    pages: Mapping[str, Mapping[str, Any]],
    bubbles: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    mark = str(bubble.get("mark") or "").strip()
    source = str(bubble.get("drawing_number") or bubble.get("drawing_id") or "").strip().upper()
    handle = handle_from_ref(bubble.get("source_record_id"))
    base = {
        "bubble_id": bubble.get("bubble_id") or bubble.get("occurrence_id") or mark,
        "mark": mark,
        "source_drawing": source,
        "occurrence_id": bubble.get("occurrence_id"),
        "discipline": bubble.get("discipline"),
        "evidence_refs": list(bubble.get("evidence_refs") or ()),
        "cad_entity": cad_entity_key(source, handle),
        "same_as": bool(bubble.get("same_as")),
    }
    parsed = parse_target_drawing(mark)
    if parsed is not None:
        drawing, sequence = parsed
        page = pages.get(drawing)
        if page is not None:
            return {
                **base,
                "status": "has_target_page",
                "reason": "drawing_number_mark",
                "target_drawing": drawing,
                "sequence": sequence,
                "target_title": page.get("title"),
            }
        return {
            **base,
            "status": "unresolved",
            "reason": "no_target_sheet",
            "target_drawing": drawing,
            "sequence": sequence,
        }
    if mark.upper() in pages:
        page = pages[mark.upper()]
        return {
            **base,
            "status": "has_target_page",
            "reason": "drawing_number_mark",
            "target_drawing": mark.upper(),
            "sequence": None,
            "target_title": page.get("title"),
        }
    section = SECTION_MARK_RE.fullmatch(mark)
    if section is not None:
        hits = [
            item for item in pages.values()
            if _title_has_section(item.get("title"), mark)
        ]
        if len(hits) == 1:
            page = hits[0]
            return {
                **base,
                "status": "has_target_page",
                "reason": "section_title",
                "target_drawing": str(page.get("drawing_number") or "").upper(),
                "sequence": section.group(2),
                "target_title": page.get("title"),
                "dual": "one_way",
            }
        return {
            **base,
            "status": "unresolved",
            "reason": (
                "section_title_not_unique" if len(hits) > 1 else "section_title_missing"
            ),
        }
    if bubble.get("same_as"):
        detail = _unique_same_page_detail(bubble, bubbles)
        if detail is not None:
            return {
                **base,
                "status": "has_target_detail",
                "reason": "same_page_same_as",
                "target_drawing": source,
                "sequence": mark,
            }
        return {
            **base,
            "status": "unresolved",
            "reason": "same_as_no_unique_detail",
        }
    return {
        **base,
        "status": "unresolved",
        "reason": "not_a_drawing_number",
    }


def _unique_same_page_detail(
    bubble: Mapping[str, Any],
    bubbles: Sequence[Mapping[str, Any]],
) -> Mapping[str, Any] | None:
    mark = str(bubble.get("mark") or "").strip()
    drawing = str(bubble.get("drawing_number") or "").strip().upper()
    self_key = _bubble_key(bubble)
    hits = [
        item for item in bubbles
        if _bubble_key(item) != self_key
        and str(item.get("drawing_number") or "").strip().upper() == drawing
        and str(item.get("mark") or "").strip() == mark
        and item is not bubble
    ]
    if len(hits) == 1:
        return hits[0]
    return None


def _title_has_section(title: Any, mark: str) -> bool:
    found = SECTION_TITLE_RE.findall(str(title or ""))
    return mark in found and found.count(mark) == 1


def _storey_payloads(port: Any) -> list[dict[str, Any]]:
    packs: list[dict[str, Any]] = []
    loader = getattr(port, "storey_height_payloads", None)
    if callable(loader):
        for item in loader() or ():
            if isinstance(item, Mapping):
                packs.append(dict(item))
        return packs
    single = getattr(port, "storey_height_payload", None)
    payload = single() if callable(single) else None
    if isinstance(payload, Mapping) and payload:
        packs.append({
            "discipline": getattr(port, "discipline", None) or "structure",
            "root_name": getattr(port, "root_name", "") or "",
            "payload": payload,
        })
    return packs


def _evidences_from_payload(pack: Mapping[str, Any]) -> list[dict[str, Any]]:
    payload = pack.get("payload") if isinstance(pack.get("payload"), Mapping) else pack
    root_name = str(pack.get("root_name") or payload.get("root_name") or "")
    found: list[dict[str, Any]] = []
    notes = payload.get("notes") if isinstance(payload.get("notes"), Mapping) else {}
    notes_drawing = str(notes.get("drawing_number") or "")
    for item in notes.get("heights") or ():
        if not isinstance(item, Mapping):
            continue
        found.append(_evidence(
            side="architecture",
            kind="notes_clause",
            storey_label=item.get("label"),
            quantity="storey_height_m",
            value_m=item.get("height_m"),
            drawing_id=notes_drawing,
            root_name=root_name,
            evidence_refs=item.get("evidence_refs") or notes.get("evidence_refs"),
            source_text=notes.get("source_text"),
        ))
    table = payload.get("storey_table") if isinstance(payload.get("storey_table"), Mapping) else {}
    table_drawing = str(table.get("drawing_number") or "")
    for item in table.get("rows") or ():
        if not isinstance(item, Mapping):
            continue
        found.append(_evidence(
            side="structure",
            kind="storey_table",
            storey_label=item.get("label"),
            quantity="storey_height_m",
            value_m=item.get("height_m"),
            drawing_id=table_drawing,
            root_name=root_name,
            evidence_refs=item.get("evidence_refs") or table.get("evidence_refs"),
        ))
        found.append(_evidence(
            side="structure",
            kind="storey_table",
            storey_label=item.get("label"),
            quantity="floor_elevation_m",
            value_m=item.get("elevation_m"),
            drawing_id=table_drawing,
            root_name=root_name,
            evidence_refs=item.get("evidence_refs") or table.get("evidence_refs"),
        ))
    ladder = payload.get("column_ladder") if isinstance(payload.get("column_ladder"), Mapping) else {}
    segments = list(ladder.get("segments") or ())
    first = segments[0] if segments and isinstance(segments[0], Mapping) else {}
    if ladder.get("bottom_elevation_m") is not None:
        found.append(_evidence(
            side="structure",
            kind="column_ladder",
            storey_label="一层",
            quantity="floor_elevation_m",
            value_m=ladder.get("bottom_elevation_m"),
            drawing_id=str(first.get("drawing_number") or ""),
            root_name=root_name,
            evidence_refs=ladder.get("evidence_refs") or first.get("evidence_refs"),
            source_text=first.get("title"),
        ))
    for item in payload.get("architectural_plan_datums") or ():
        if not isinstance(item, Mapping):
            continue
        found.append(_evidence(
            side="architecture",
            kind="plan_datum",
            storey_label=item.get("level_name") or item.get("label"),
            quantity="floor_elevation_m",
            value_m=item.get("elevation_m"),
            drawing_id=str(item.get("drawing_number") or ""),
            root_name=root_name,
            evidence_refs=item.get("evidence_refs"),
        ))
    return [item for item in found if item.get("storey_label") and item.get("quantity")]


def _evidence(
    *,
    side: str,
    kind: str,
    storey_label: Any,
    quantity: str,
    value_m: Any,
    drawing_id: str,
    root_name: str,
    evidence_refs: Any = None,
    source_text: Any = None,
) -> dict[str, Any]:
    return {
        "side": side,
        "kind": kind,
        "storey_label": _canonical_label(storey_label),
        "quantity": quantity,
        "value_m": _to_float(value_m),
        "drawing_id": drawing_id,
        "root_name": root_name,
        "source_text": source_text,
        "evidence_refs": [str(item) for item in (evidence_refs or ()) if item],
        "chosen": False,
    }


def _dedupe_evidences(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    seen: set[tuple[Any, ...]] = set()
    found: list[dict[str, Any]] = []
    for row in rows:
        key = (
            row.get("side"),
            row.get("kind"),
            row.get("storey_label"),
            row.get("quantity"),
            row.get("drawing_id"),
            _value_key(row.get("value_m")),
        )
        if key in seen:
            continue
        seen.add(key)
        found.append(dict(row))
    found.sort(
        key=lambda item: (
            str(item.get("side") or ""),
            _ordinal(item.get("storey_label")),
            str(item.get("quantity") or ""),
            str(item.get("kind") or ""),
        )
    )
    return found


def _discrepancies_from(evidences: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
    for item in evidences:
        if item.get("value_m") is None:
            continue
        key = (str(item.get("storey_label") or ""), str(item.get("quantity") or ""))
        groups.setdefault(key, []).append(item)
    found: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    for (label, quantity), rows in groups.items():
        for left, right in _distinct_pairs(rows):
            if _values_equal(left.get("value_m"), right.get("value_m")):
                continue
            if left.get("side") == right.get("side") and left.get("kind") == right.get("kind"):
                continue
            key = (
                label,
                quantity,
                left.get("side"),
                left.get("kind"),
                _value_key(left.get("value_m")),
                right.get("side"),
                right.get("kind"),
                _value_key(right.get("value_m")),
            )
            if key in seen:
                continue
            seen.add(key)
            found.append({
                "storey_label": label,
                "quantity": quantity,
                "left": _side_quote(left),
                "right": _side_quote(right),
                "adjudicated": False,
                "evidence_refs": list(
                    dict.fromkeys(
                        [*(left.get("evidence_refs") or ()), *(right.get("evidence_refs") or ())]
                    )
                ),
            })
    found.sort(
        key=lambda item: (
            _ordinal(item.get("storey_label")),
            str(item.get("quantity") or ""),
            str(item["left"].get("side") or ""),
        )
    )
    return found


def _distinct_pairs(
    rows: Sequence[Mapping[str, Any]],
) -> list[tuple[Mapping[str, Any], Mapping[str, Any]]]:
    pairs: list[tuple[Mapping[str, Any], Mapping[str, Any]]] = []
    for index, left in enumerate(rows):
        for right in rows[index + 1:]:
            pairs.append((left, right))
    return pairs


def _side_quote(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "side": row.get("side"),
        "kind": row.get("kind"),
        "value_m": row.get("value_m"),
        "drawing_id": row.get("drawing_id"),
        "root_name": row.get("root_name"),
        "source_text": row.get("source_text"),
    }


def _side_rows(evidences: Sequence[Mapping[str, Any]], side: str) -> list[dict[str, Any]]:
    by_label: dict[str, dict[str, Any]] = {}
    for item in evidences:
        if item.get("side") != side:
            continue
        label = str(item.get("storey_label") or "")
        row = by_label.setdefault(
            label,
            {
                "side": side,
                "storey_label": label,
                "height_m": None,
                "floor_elevation_m": None,
                "drawing_id": item.get("drawing_id"),
                "kind": item.get("kind"),
                "sources": [],
            },
        )
        quantity = str(item.get("quantity") or "")
        if quantity == "storey_height_m" and row.get("height_m") is None:
            row["height_m"] = item.get("value_m")
            row["drawing_id"] = item.get("drawing_id")
            row["kind"] = item.get("kind")
        if quantity == "floor_elevation_m" and row.get("floor_elevation_m") is None:
            row["floor_elevation_m"] = item.get("value_m")
        row["sources"].append({
            "kind": item.get("kind"),
            "quantity": quantity,
            "value_m": item.get("value_m"),
            "drawing_id": item.get("drawing_id"),
        })
    rows = list(by_label.values())
    rows.sort(key=lambda item: _ordinal(item.get("storey_label")))
    return rows


def _elevation_marks(port: Any) -> list[Any]:
    loader = getattr(port, "elevation_marks", None)
    if callable(loader):
        return [dict(item) for item in (loader() or ()) if isinstance(item, Mapping)]
    return []


def _sheet_links(port: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for item in _sheet_number_rows(port):
        title = str(item.get("title") or "")
        token = _title_storey_label(title)
        if not token:
            continue
        found.append({
            "drawing_id": str(item.get("drawing_number") or ""),
            "title": title,
            "storey_label": token,
            "discipline": item.get("discipline"),
        })
    return found


def _table_rows(port: Any) -> list[Mapping[str, Any]]:
    loader = getattr(port, "table_rows", None)
    if callable(loader):
        return [item for item in (loader() or ()) if isinstance(item, Mapping)]
    return []


def _column_page_rows(port: Any) -> list[Mapping[str, Any]]:
    loader = getattr(port, "column_page_rows", None)
    if callable(loader):
        return [item for item in (loader() or ()) if isinstance(item, Mapping)]
    return []


def _index_bubbles(port: Any) -> list[Mapping[str, Any]]:
    loader = getattr(port, "index_bubble_rows", None)
    if callable(loader):
        return [item for item in (loader() or ()) if isinstance(item, Mapping)]
    return []


def _sheet_number_rows(port: Any) -> list[Mapping[str, Any]]:
    loader = getattr(port, "sheet_number_rows", None)
    if callable(loader):
        return [item for item in (loader() or ()) if isinstance(item, Mapping)]
    sheets = getattr(port, "list_sheets", None)
    if not callable(sheets):
        return []
    payload = sheets() or {}
    return [
        {
            "drawing_number": item.get("drawing_id") or item.get("drawing_number"),
            "title": item.get("title") or item.get("sheet_name"),
        }
        for item in (payload.get("sheets") or ())
        if isinstance(item, Mapping)
    ]


def _row_drawing(item: Mapping[str, Any], tables: Sequence[Mapping[str, Any]]) -> str:
    drawing = str(item.get("drawing_number") or item.get("drawing_id") or "")
    if drawing:
        return drawing
    refs = set(str(ref) for ref in (item.get("evidence_refs") or ()))
    for table in tables:
        for cell in (table.get("cells") or ()):
            if not isinstance(cell, Mapping):
                continue
            source = str(cell.get("source_record_id") or "")
            handle = str(cell.get("handle") or "")
            if source in refs or (handle and any(handle in str(ref) for ref in refs)):
                return str(table.get("drawing_number") or table.get("drawing_id") or "")
        for nested in table.get("tables") or ():
            if not isinstance(nested, Mapping):
                continue
            for cell in nested.get("cells") or ():
                if not isinstance(cell, Mapping):
                    continue
                source = str(cell.get("source_record_id") or "")
                if source in refs:
                    return str(table.get("drawing_number") or "")
    if len(tables) == 1:
        return str(tables[0].get("drawing_number") or "")
    for table in tables:
        if str(table.get("drawing_number") or "") == "W01":
            return "W01"
    return str(tables[0].get("drawing_number") or "") if tables else ""


def _candidate_mark(candidate: Mapping[str, Any]) -> str:
    for key in ("member_mark", "mark"):
        text = str(candidate.get(key) or "").strip()
        if text:
            return text
    raw = candidate.get("member_mark_candidates")
    if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
        for item in raw:
            if isinstance(item, Mapping):
                text = str(item.get("value") or item.get("mark") or "").strip()
                if text:
                    return text
            elif str(item).strip():
                return str(item).strip()
    return ""


def _canonical_label(value: Any) -> str:
    compact = _normalise(value).removeprefix("地上")
    if compact in {"屋面", "屋顶"}:
        return compact
    match = re.fullmatch(r"(地下)?([一二三四五六七八九十\d]+)层", compact)
    if match is None:
        return compact
    number = _chinese_int(match.group(2))
    if number is None:
        return compact
    prefix = "地下" if match.group(1) else ""
    inverse = {item: token for token, item in CHINESE_INT.items()}
    return f"{prefix}{inverse.get(number, number)}层"


def _ordinal(label: Any) -> int:
    compact = _canonical_label(label)
    if compact in {"屋面", "屋顶"}:
        return 90
    match = re.fullmatch(r"(地下)?([一二三四五六七八九十\d]+)层", compact)
    if match is None:
        return 99
    number = _chinese_int(match.group(2))
    if number is None:
        return 99
    return -number if match.group(1) else number


def _title_storey_label(title: str) -> str | None:
    compact = _normalise(title)
    tokens = re.findall(r"(地下[一二三四五六七八九十\d]+层|[一二三四五六七八九十\d]+层|屋面|屋顶)", compact)
    labels = {_canonical_label(item) for item in tokens}
    if len(labels) != 1:
        return None
    return next(iter(labels))


def _chinese_int(value: str) -> int | None:
    if str(value).isdigit():
        return int(value)
    return CHINESE_INT.get(value)


def _normalise(value: Any) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(value or ""))).strip()


def _to_float(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(str(value).replace("−", "-"))
    except (TypeError, ValueError):
        return None


def _value_key(value: Any) -> str:
    number = _to_float(value)
    if number is None:
        return ""
    return f"{number:.6f}"


def _values_equal(left: Any, right: Any) -> bool:
    a = _to_float(left)
    b = _to_float(right)
    if a is None or b is None:
        return a is None and b is None
    return abs(a - b) <= VALUE_TOL


def _bubble_key(bubble: Mapping[str, Any]) -> str:
    return "|".join(
        (
            str(bubble.get("source_record_id") or ""),
            str(bubble.get("occurrence_id") or ""),
            str(bubble.get("bubble_id") or ""),
        )
    )


def _empty_storey(warning: str) -> dict[str, Any]:
    return {
        "emitted_fact_refs": [],
        "warnings": [warning],
        "count": 0,
        "discrepancy_count": 0,
        "labels": [],
        "items": [],
        "sides": {"architecture": [], "structure": []},
        "discrepancies": [],
        "elevation_marks": [],
    }


def _empty_schedule(warning: str) -> dict[str, Any]:
    return {
        "emitted_fact_refs": [],
        "warnings": [warning],
        "count": 0,
        "parsed_count": 0,
        "unresolved_count": 0,
        "identity_row_count": 0,
        "labels": [],
        "items": [],
        "reason_counts": {},
        "coverage": {},
    }


def _empty_index(warning: str) -> dict[str, Any]:
    return {
        "emitted_fact_refs": [],
        "warnings": [warning],
        "count": 0,
        "bound_count": 0,
        "unbound_count": 0,
        "labels": [],
        "items": [],
        "reason_counts": {},
        "discipline_counts": {},
    }


def companion_compiler_roots(root: Path) -> list[Path]:
    name = Path(root).name
    parent = Path(root).parent
    pairs = (
        ("-structure", "-architecture"),
        ("-architecture", "-structure"),
        ("_structure", "_architecture"),
        ("_architecture", "_structure"),
    )
    found: list[Path] = []
    for suffix, other in pairs:
        if name.endswith(suffix):
            candidate = parent / f"{name[: -len(suffix)]}{other}"
            if candidate.is_dir() and candidate.resolve() != Path(root).resolve():
                found.append(candidate)
    return found


def load_json_mapping(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return dict(payload) if isinstance(payload, Mapping) else {}


def infer_discipline(root: Path) -> str:
    name = root.name.casefold()
    if "architecture" in name or name.endswith("-a"):
        return "architecture"
    if "structure" in name or name.endswith("-s"):
        return "structure"
    return "unknown"


__all__ = [
    "SECTION_DETAIL_SOURCE",
    "assemble_storey_elevation",
    "column_mark_coverage",
    "companion_compiler_roots",
    "harvest_column_schedule_rows",
    "harvest_door_window_schedule_rows",
    "make_column_schedule_executor",
    "make_door_window_schedule_executor",
    "make_section_index_executor",
    "make_storey_elevation_executor",
    "p1_executors",
    "reconcile_section_index",
    "section_detail_schedule",
]
