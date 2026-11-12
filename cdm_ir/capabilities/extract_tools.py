"""Ground-native extract exemplars. Reads imported Ground only; never the old pipeline."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from cdm_ir.capabilities.cad_entity import cad_entity_key
from cdm_ir.capabilities.envelope import (
    empty_counts,
    empty_refs,
    wrap_empty,
    wrap_ok,
    wrap_truncated,
)
from cdm_ir.capabilities.drawing_scope import (
    DRAWING_IDS_FIELD,
    DrawingScope,
    DrawingScopeError,
    elsewhere_hints,
    elsewhere_warning,
    grouped_pages,
    in_parallel,
    prepend_hints,
    resolve_drawing_scope,
    scope_error,
)
from cdm_ir.capabilities.paging import limit_warnings
from cdm_ir.ground.index.sqlite_index import drawing_key, fact_drawing_key
from cdm_ir.kernel.contracts import RecordScope, canonical_hash, stable_id
from cdm_ir.review.evidence_boxes import (
    CROSS_SHEET_VALUE_KIND,
    DrawingInfo,
    drawing_catalog,
    formal_number_label,
)
from cdm_ir.spatial.axis_geometry import bbox, classify_axis_label
from cdm_ir.spatial.grids import grid_axis_id, grid_system_id


# Server-owned tolerances. Never appear in LLM-visible input schema.
AXIS_SNAP_TOL_MM = 1.0
LABEL_MATCH_TOL_MM = 1.0
SEARCH_TEXT_MAX_ITEMS = 20
# A cross-sheet value repeats the words of the note it was read from, filed under the member's
# drawing, one per member group: a text search finds the note itself, never these copies.
SEARCH_SKIPPED_KINDS = frozenset({CROSS_SHEET_VALUE_KIND})
SEARCH_FETCH_MAX = 1000
AXIS_SOURCE_QUERY_LIMIT = 500
_AXIS_FAMILY_TOKENS = frozenset({"axis", "grid", "tch"})
_LABEL_KEYS = ("label", "text", "raw_text", "mark", "name", "title", "value")
AXIS_EMPTY_RECOVERY = (
    "当前 Ground 没有轴源事实。先 extract.sheet_census 认页，"
    "再调 extract.axis_grid 投影编译岛已 resolve 的轴网。"
    "不要打 stub extract.axis_extractor。"
)


def extract_executors(
    index: Any | None = None,
    intake_port: Any | None = None,
    *,
    compiler_outputs_dir: Any | None = None,
    assist_overlay: Any | None = None,
) -> dict[str, Callable[..., Any]]:
    from cdm_ir.capabilities.column_slab_tools import COLUMN_EXTRACTOR_ID
    from cdm_ir.capabilities.intake_tools import (
        NullIntakeCatalogPort,
        make_region_extractor_executor,
        make_sheet_census_executor,
        make_title_block_extractor_executor,
    )
    from cdm_ir.capabilities.structure_specialist_ground import (
        make_structure_specialist_ground_executor,
    )

    port = intake_port if intake_port is not None else NullIntakeCatalogPort()
    from cdm_ir.capabilities.identity_tools import identity_executors
    from cdm_ir.capabilities.p1_extractors import p1_executors

    column_slab = column_slab_executors(compiler_outputs_dir, assist_overlay=assist_overlay)
    return {
        "ground.search_text": make_search_text_executor(index, compiler_outputs_dir=compiler_outputs_dir),
        "extract.axis_grid": make_axis_grid_executor(index, intake_port=port),
        "extract.sheet_census": make_sheet_census_executor(port),
        "extract.region_extractor": make_region_extractor_executor(port),
        "extract.title_block_extractor": make_title_block_extractor_executor(port),
        "extract.structure_specialist_ground": make_structure_specialist_ground_executor(port),
        **identity_executors(port),
        **p1_executors(port, section_rows=column_slab[COLUMN_EXTRACTOR_ID]),
        **column_slab,
    }


def column_slab_executors(
    compiler_outputs_dir: Any | None = None,
    *,
    assist_overlay: Any | None = None,
) -> dict[str, Callable[..., Any]]:
    """``extract.column_extractor``, ``extract.slab_extractor`` and the wall tool
    ``extract.structure_wall_band_extractor`` on one sheet port.

    Without compiler outputs they stay enabled and answer ``precondition_missing``.
    ``assist_overlay`` is the read-only proposal reader, never a model runner.
    """

    from cdm_ir.capabilities.column_slab_tools import (
        COLUMN_EXTRACTOR_ID,
        SLAB_EXTRACTOR_ID,
        make_column_extractor_executor,
        make_slab_extractor_executor,
    )
    from cdm_ir.capabilities.sheet_entities import CompilerSheetEntityPort
    from cdm_ir.capabilities.wall_tools import WALL_EXTRACTOR_ID, make_wall_extractor_executor

    port = CompilerSheetEntityPort(compiler_outputs_dir) if compiler_outputs_dir else None
    return {
        COLUMN_EXTRACTOR_ID: make_column_extractor_executor(port, assist_overlay=assist_overlay),
        SLAB_EXTRACTOR_ID: make_slab_extractor_executor(port, assist_overlay=assist_overlay),
        WALL_EXTRACTOR_ID: make_wall_extractor_executor(port, assist_overlay=assist_overlay),
    }


def register_extract_capabilities(registry: Any, context_factory: Any = None) -> None:
    """Register extract exemplars onto a catalog that does not yet contain them."""

    del context_factory
    from cdm_ir.capabilities.catalog import build_full_catalog

    build_full_catalog(registry, index=getattr(registry, "index", None), executors=extract_executors())


def make_search_text_executor(
    bound_index: Any | None = None, *, compiler_outputs_dir: Any | None = None,
) -> Callable[..., Any]:
    """Search the drawings ``drawing_ids`` names (one page each, several grouped); hits on other
    drawings are only counted, in a warning.

    ``compiler_outputs_dir`` gives the drawing catalog: formal numbers in, formal numbers on the cards.
    """

    def execute_search_text(
        parameters: Mapping[str, Any], context: Any
    ) -> dict[str, Any]:
        index = _resolve_index(context, bound_index)
        if index is None:
            raise RuntimeError("Ground index is absent; run the index command first")
        text = str(parameters.get("text") or "")
        requested = max(1, int(parameters.get("limit") or SEARCH_TEXT_MAX_ITEMS))
        limit = min(requested, SEARCH_TEXT_MAX_ITEMS)
        scope = _read_scope(context)
        catalog = drawing_catalog(compiler_outputs_dir)
        try:
            drawings = resolve_drawing_scope(parameters.get(DRAWING_IDS_FIELD), catalog)
        except DrawingScopeError as error:
            return scope_error("ground.search_text", error)
        project_ref = scope.project_ref if scope else None

        def one(drawing: str) -> dict[str, Any]:
            fetch = limit + 1
            while True:
                found = index.search(text, project_ref=project_ref, drawing=drawing, substring=True, limit=fetch)
                rows = [row for row in found if row.get("fact_kind") not in SEARCH_SKIPPED_KINDS]
                if len(rows) > limit or len(found) < fetch or fetch >= SEARCH_FETCH_MAX:
                    break
                fetch = min(fetch * 4, SEARCH_FETCH_MAX)
            truncated = len(rows) > limit
            rows = rows[:limit]
            records = _index_get_many(index, [str(row["record_id"]) for row in rows])
            facts = [_search_card(row, record, catalog) for row, record in zip(rows, records)]
            warnings = limit_warnings(
                requested, SEARCH_TEXT_MAX_ITEMS, paged=False,
                more="还有命中未返回，请换更具体的 text 再查。" if truncated else "",
            )
            return _search_envelope(
                text, facts, _searched(catalog, drawing),
                limit=limit, truncated=truncated, warnings=warnings,
            )

        pages = in_parallel(one, list(drawings.ids))
        envelope = pages[0] if len(pages) == 1 else grouped_pages("ground.search_text", drawings, pages, items_key="facts")
        elsewhere = hits_elsewhere(index, text, project_ref, drawings)
        hint = elsewhere_warning(elsewhere, catalog, what=f"「{text.strip()}」的命中")
        if hint:
            envelope.setdefault("warnings", []).append(hint)
        return prepend_hints(envelope, elsewhere_hints(
            elsewhere, catalog, tool="ground.search_text", args=parameters, what=f"「{text.strip()}」的命中",
        ))

    execute_search_text.capability_id = "ground.search_text"
    execute_search_text.enabled = True
    return execute_search_text


def hits_elsewhere(
    index: Any, text: str, project_ref: str | None, drawings: DrawingScope, *, substring: bool = True,
) -> dict[str, int]:
    """Drawing → how many hits for ``text`` it has, for the drawings the call did not name;
    ``substring`` matching as the call's own search does."""

    wanted = drawings.upper()
    found: dict[str, int] = {}
    for row in index.search(text, project_ref=project_ref, substring=substring, limit=SEARCH_FETCH_MAX):
        if row.get("fact_kind") in SEARCH_SKIPPED_KINDS:
            continue
        drawing = drawing_key(row.get("drawing_ref"))
        if drawing and drawing.upper() not in wanted:
            found[drawing] = found.get(drawing, 0) + 1
    return found


def _searched(catalog: Mapping[str, DrawingInfo], drawing: str) -> dict[str, Any]:
    """Where a search looked, as the model would name it in ``drawing_ids``."""

    info = catalog.get(drawing)
    searched = {"drawing_id": drawing}
    if info is not None and info.number:
        searched["formal_number"] = formal_number_label(info.number)
    if info is not None and info.title:
        searched["drawing_title"] = info.title
    return searched


def _search_card(
    row: Mapping[str, Any], record: Mapping[str, Any] | None, catalog: Mapping[str, DrawingInfo],
) -> dict[str, Any]:
    card: dict[str, Any] = {
        "fact_ref": str(row["record_id"]),
        "fact_kind": row.get("fact_kind"),
        "producer": row.get("producer"),
        "title": row.get("title"),
        "evidence_class": row.get("evidence_class"),
    }
    if record is not None:
        payload = _payload(record)
        box = bbox(payload.get("bbox") or payload.get("extents"))
        if box is not None:
            card["bbox"] = list(box)
            card["unit"] = "mm"
        drawing = fact_drawing_key(record)
        if drawing:
            card["drawing_id"] = drawing
            info = catalog.get(drawing)
            if info is not None and info.number:
                card["formal_number"] = formal_number_label(info.number)
    return {key: value for key, value in card.items() if value is not None}


def _search_envelope(
    text: str,
    facts: list[dict[str, Any]],
    searched: Mapping[str, Any],
    *,
    limit: int,
    truncated: bool,
    warnings: list[str],
) -> dict[str, Any]:
    where = f"图纸 {searched.get('formal_number') or searched['drawing_id']} 上"
    quoted = f"「{text.strip() or '查询'}」"
    refs = empty_refs()
    refs["facts"] = [card["fact_ref"] for card in facts]
    data = {"facts": facts, "emitted_fact_refs": list(refs["facts"]), "searched": dict(searched)}
    page = {"page": 1, "limit": limit, "next": None}
    if not facts:
        return wrap_empty(
            "ground.search_text", f"{where}没有匹配{quoted}的 Ground 文本。", data,
            refs=refs, page=page, warnings=warnings,
        )
    if truncated:
        return wrap_truncated(
            "ground.search_text",
            f"{where}命中多于 {len(facts)} 条{quoted}，本次返回 {len(facts)}。要看其余命中请换更具体的 text。",
            data,
            counts=empty_counts(total=None, returned=len(facts), truncated=True),
            refs=refs, page=page, warnings=[*warnings, "result_size_truncated", "total_unknown"],
        )
    return wrap_ok(
        "ground.search_text", f"{where}命中 {len(facts)} 条{quoted}。", data,
        counts=empty_counts(total=len(facts), returned=len(facts), truncated=False),
        refs=refs, page=page, warnings=warnings,
    )


def make_axis_grid_executor(
    bound_index: Any | None = None,
    intake_port: Any | None = None,
) -> Callable[..., Any]:
    def execute_axis_grid(
        parameters: Mapping[str, Any], context: Any
    ) -> dict[str, Any]:
        index = _resolve_index(context, bound_index)
        writer = getattr(context, "writer", None)
        reproject = (
            intake_port is not None
            and writer is not None
            and not parameters.get("fact_refs")
        )
        if reproject:
            # The compiler outputs are where these facts come from, so read them
            # on every intake rather than only on the first. Reading Ground back
            # instead means a sheet keeps the names it was first filed under no
            # matter how many times the extractor is corrected and re-run.
            sources, source_truncated = [], False
        elif index is None and intake_port is not None:
            sources, source_truncated = [], False
        else:
            sources, source_truncated = _collect_axis_sources(parameters, context, index)
        base_warnings = ["axis_source_query_truncated"] if source_truncated else []
        if not _has_axis_grid_source(sources) and intake_port is not None:
            sources = _project_compiler_axis_sources(
                intake_port, context, writer, sources,
            )
        if not _has_axis_grid_source(sources) and reproject and index is not None:
            # The outputs tree has no grid to project. Fall back to whatever
            # Ground already holds rather than reporting the page as gridless.
            sources, source_truncated = _collect_axis_sources(parameters, context, index)
            base_warnings = ["axis_source_query_truncated"] if source_truncated else []
        if not _has_axis_grid_source(sources):
            return _no_axes(base_warnings)
        if writer is None:
            raise RuntimeError("Ground writer is absent for extract.axis_grid")
        from cdm_ir.capabilities.intake_tools import _append_facts

        assembled = assemble_axis_grid(sources)
        if not assembled["count"]:
            # Axis-family facts without one axis label (an earlier axis_grid): a grid
            # of 0 axes would only replace the project's latest real one.
            return _no_axes(base_warnings)
        source_refs = tuple(item["source_ref"] for item in sources)
        revision_hash = _aggregate_source_revision(sources)
        scope = _context_scope(context) or _record_scope(sources[0]["record"])
        member_summaries: list[dict[str, Any]] = []
        pending: list[dict[str, Any]] = []
        for member in assembled["members"]:
            member_summaries.append(_axis_member_summary(member))
            pending.append({
                "stable_key": stable_id(
                    "ground.axis-member",
                    scope.project_ref,
                    grid_axis_id(revision_hash[:16], member["label"]),
                ),
                "scope": scope,
                "fact_kind": "axis_member",
                "value": _axis_member_value(member),
                "source_revision_hash": revision_hash,
                "input_refs": tuple(member["source_refs"]),
                "unit": "mm",
            })
        pending.append({
            "stable_key": stable_id(
                "ground.axis-grid",
                scope.project_ref,
                grid_system_id(revision_hash[:16]),
            ),
            "scope": scope,
            "fact_kind": "axis_grid",
            "value": {
                "labels": list(assembled["labels"]),
                "count": assembled["count"],
                "bbox": assembled["bbox"],
                "members": member_summaries,
            },
            "source_revision_hash": revision_hash,
            "input_refs": source_refs,
            "unit": "mm",
        })
        emitted = [ref for ref, _reused in _append_facts(writer, context, pending)]
        items = []
        for index, member in enumerate(assembled["members"]):
            card = {
                "label": member["label"],
                "family": member["family"],
                "unit": "mm",
            }
            if index < len(emitted) - 1:
                card["fact_ref"] = emitted[index]
            if member.get("bbox") is not None:
                card["bbox"] = list(member["bbox"])
            if member.get("cad_entity"):
                card["cad_entity"] = member["cad_entity"]
            items.append(card)
        result: dict[str, Any] = {
            "emitted_fact_refs": emitted,
            "labels": list(assembled["labels"]),
            "count": assembled["count"],
            "warnings": list(base_warnings),
            "unit": "mm",
            "items": items,
        }
        if assembled["bbox"] is not None:
            result["bbox"] = list(assembled["bbox"])
        return result

    execute_axis_grid.capability_id = "extract.axis_grid"
    execute_axis_grid.enabled = True
    return execute_axis_grid


def assemble_axis_grid(sources: list[dict[str, Any]]) -> dict[str, Any]:
    """Pure assembly: labels, counts, bbox. No files, no raw polylines."""

    grouped: dict[str, dict[str, Any]] = {}
    boxes: list[tuple[float, float, float, float]] = []
    for item in sources:
        label = item.get("label")
        family = item.get("family")
        box = item.get("bbox")
        if box is not None:
            boxes.append(box)
        if not label:
            continue
        current = grouped.get(label)
        if current is None:
            grouped[label] = {
                "label": label,
                "family": family or "unknown",
                "bbox": list(box) if box is not None else None,
                "source_refs": [item["source_ref"]],
                "cad_entity": item.get("cad_entity"),
                "drawing_id": item.get("drawing_id"),
            }
            continue
        if item["source_ref"] not in current["source_refs"]:
            current["source_refs"].append(item["source_ref"])
        current["bbox"] = _union_bbox(current["bbox"], box)
        if not current.get("cad_entity") and item.get("cad_entity"):
            current["cad_entity"] = item["cad_entity"]
    labels = sorted(grouped)
    members = [grouped[label] for label in labels]
    return {
        "labels": labels,
        "count": len(members),
        "bbox": _union_many(boxes),
        "members": members,
    }


def _collect_axis_sources(
    parameters: Mapping[str, Any], context: Any, index: Any
) -> tuple[list[dict[str, Any]], bool]:
    """Return (sources, truncated); truncated means the filtered query hit its cap.

    Without ``fact_refs`` the sources are the axis and text facts on the read
    scope's drawing (the whole project when it names none); named refs are
    taken as given, only kept to the project.
    """

    requested = tuple(str(item) for item in (parameters.get("fact_refs") or ()))
    allowed = set(getattr(context, "allowed_fact_refs", ()) or ())
    scope = _read_scope(context)
    project_ref = scope.project_ref if scope else None
    records: list[tuple[str, Mapping[str, Any]]] = []
    truncated = False
    if requested:
        if index is None:
            raise RuntimeError("Ground index is absent; run the index command first")
        wanted = [
            reference
            for reference in requested
            if not allowed or reference in allowed
        ]
        for reference, record in zip(wanted, _index_get_many(index, wanted)):
            if record is not None:
                records.append((reference, record))
    else:
        if index is None:
            raise RuntimeError("Ground index is absent; run the index command first")
        rows = index.query(
            project_ref=project_ref,
            drawing=drawing_key(scope.drawing_ref) if scope else None,
            evidence_classes=("axis", "text"),
            limit=AXIS_SOURCE_QUERY_LIMIT + 1,
        )
        truncated = len(rows) > AXIS_SOURCE_QUERY_LIMIT
        rows = rows[:AXIS_SOURCE_QUERY_LIMIT]
        wanted = [str(row["record_id"]) for row in rows]
        for reference, record in zip(wanted, _index_get_many(index, wanted)):
            if record is not None:
                records.append((reference, record))
    return _axis_sources_from_records(records, project_ref), truncated


def _axis_sources_from_records(
    records: list[tuple[str, Mapping[str, Any]]], project_ref: str | None
) -> list[dict[str, Any]]:
    sources: list[dict[str, Any]] = []
    for reference, record in records:
        record_scope = record.get("scope") if isinstance(record.get("scope"), Mapping) else {}
        if project_ref is not None and record_scope.get("project_ref") != project_ref:
            continue
        if not is_axis_source_kind(
            str(record.get("fact_kind") or ""),
            str(record.get("evidence_class") or ""),
            record,
        ):
            continue
        payload = _payload(record)
        label_text = _first_label(payload)
        classified = classify_axis_label(label_text) if label_text else None
        box = bbox(payload.get("bbox") or payload.get("extents"))
        drawing = str(payload.get("drawing_id") or "").strip()
        cad = payload.get("cad_entity") or cad_entity_key(
            drawing, str(payload.get("handle") or "").strip() or None,
        )
        sources.append({
            "source_ref": reference,
            "record": record,
            "label": classified[0] if classified else None,
            "family": classified[1] if classified else None,
            "bbox": box,
            "kind": str(record.get("fact_kind") or ""),
            "cad_entity": cad,
            "drawing_id": drawing,
        })
    return sources


def _project_compiler_axis_sources(
    port: Any,
    context: Any,
    writer: Any,
    existing: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    from cdm_ir.capabilities.axis_projection import load_compiler_axis_sources
    from cdm_ir.capabilities.intake_tools import _append_facts

    projected = load_compiler_axis_sources(port)
    if not projected:
        return existing
    scope = _context_scope(context)
    revision_hash = _aggregate_source_revision(projected) if projected else ""
    if not revision_hash:
        revision_hash = str(getattr(port, "catalog_revision_hash", lambda: "compiler-axis")())
    pending: list[dict[str, Any]] = []
    kept: list[dict[str, Any]] = []
    claimed: set[str] = set()
    for item in projected:
        drawing = str(item.get("drawing_id") or "")
        value = {
            "label": item["label"],
            "family": item["family"],
            "bbox": item.get("bbox"),
            "drawing_id": drawing,
            "cad_entity": item.get("cad_entity"),
            "handle": item.get("handle"),
            "compiler_ref": item["source_ref"],
            "label_status": item.get("label_status") or "",
        }
        label_source = item.get("label_source")
        cited = []
        if isinstance(label_source, Mapping):
            value["label_source"] = dict(label_source)
            cited = [
                str(label_source[key])
                for key in ("circle_ref", "text_ref")
                if label_source.get(key)
            ]
        key = _axis_source_key(
            scope.project_ref if scope else "project",
            drawing,
            str(item["family"]),
            str(item["label"]),
            str(item.get("handle") or ""),
        )
        if key in claimed:
            continue
        claimed.add(key)
        pending.append({
            "stable_key": key,
            "scope": scope,
            "fact_kind": "axis_source",
            "value": value,
            "source_revision_hash": revision_hash,
            "input_refs": tuple(
                dict.fromkeys(
                    [*( (item["source_ref"],) if item.get("source_ref") else () ), *cited]
                )
            ),
            "evidence_refs": tuple(cited),
            "unit": "mm",
        })
        kept.append(item)
    if writer is not None and pending:
        pending.extend(_retired_axis_sources(writer, scope, claimed, revision_hash))
        written = _append_facts(writer, context, pending)
        for item, (ref, _reused) in zip(kept, written):
            item["source_ref"] = ref
            item["record"] = {
                **(item.get("record") or {}),
                "source_revision_hash": revision_hash,
            }
    return existing + kept


def _axis_source_key(
    project_ref: str,
    drawing: str,
    family: str,
    label: str,
    handle: str,
) -> str:
    """An axis fact is identified by the line it was read off, not by its name.

    Two axes on one sheet may carry the same name -- three of these sheets draw
    two partial plans side by side and each names its own A and B -- and naming
    alone gave them one shared key, so one of the pair was unpickable and a
    batch carrying both aborted on a duplicate record id. Keying on the handle
    also turns a corrected reading into a new revision of the same axis rather
    than an orphan beside a newcomer.
    """

    return stable_id(
        "ground.axis-source",
        project_ref,
        drawing,
        family,
        label,
        handle or label,
    )


_WITHDRAWN_VALUE_KEYS = frozenset({"retired", "retired_reason"})


def _retired_axis_sources(
    writer: Any,
    scope: RecordScope | None,
    claimed: set[str],
    revision_hash: str,
) -> list[dict[str, Any]]:
    """Withdraw axis facts this extraction no longer makes.

    Ground is append-only, so a reading that has been corrected cannot be
    deleted -- and left alone it still answers picks. 6D11D filed nineteen axes
    off a sheet that draws no index bubble; those handles are real lines and
    keep resolving to invented names until something says otherwise.

    The withdrawal asserts nothing: no name, no geometry, no page. Restating
    the name it withdraws would leave the claim visible to everything that
    scans fact values, which is the opposite of withdrawing it. What was
    withdrawn is still readable in full at the revision this one supersedes.
    """

    facts_of_kind = getattr(writer, "facts_of_kind", None)
    if not callable(facts_of_kind):
        return []
    project_ref = scope.project_ref if scope else ""
    retired: list[dict[str, Any]] = []
    for fact in facts_of_kind("axis_source"):
        key = str(getattr(fact, "stable_key", "") or "")
        if not key or key in claimed:
            continue
        value = dict(getattr(fact, "value", None) or {})
        if value.get("retired") and set(value) <= _WITHDRAWN_VALUE_KEYS:
            continue
        fact_scope = getattr(fact, "scope", None)
        if project_ref and getattr(fact_scope, "project_ref", "") != project_ref:
            continue
        retired.append({
            "stable_key": key,
            "scope": fact_scope if fact_scope is not None else scope,
            "fact_kind": "axis_source",
            "value": {
                "retired": True,
                "retired_reason": "not_read_by_the_current_extraction",
            },
            "source_revision_hash": revision_hash,
            "input_refs": (),
            "evidence_refs": (),
        })
    return retired


def _axis_member_value(member: Mapping[str, Any]) -> dict[str, Any]:
    value: dict[str, Any] = {
        "label": member["label"],
        "family": member["family"],
        "bbox": member["bbox"],
        "source_refs": member["source_refs"],
    }
    if member.get("cad_entity"):
        value["cad_entity"] = member["cad_entity"]
    if member.get("drawing_id"):
        value["drawing_id"] = member["drawing_id"]
    return value


def _axis_member_summary(member: Mapping[str, Any]) -> dict[str, Any]:
    summary: dict[str, Any] = {
        "label": member["label"],
        "family": member["family"],
        "source_refs": member["source_refs"],
    }
    if member.get("cad_entity"):
        summary["cad_entity"] = member["cad_entity"]
    return summary


def _no_axes(warnings: list[str]) -> dict[str, Any]:
    return {
        "emitted_fact_refs": [],
        "labels": [],
        "count": 0,
        "warnings": list(warnings),
        "missing_source": "axis_family",
        "recovery_hint": AXIS_EMPTY_RECOVERY,
    }


def _has_axis_grid_source(sources: list[dict[str, Any]]) -> bool:
    for item in sources:
        if any(token in item["kind"].casefold() for token in _AXIS_FAMILY_TOKENS):
            return True
        if item.get("label"):
            return True
    return False


def is_axis_source_kind(
    fact_kind: str, evidence_class: str = "", record: Mapping[str, Any] | None = None
) -> bool:
    if evidence_class in {"axis", "text"}:
        return True
    lowered = fact_kind.casefold()
    if any(token in lowered for token in _AXIS_FAMILY_TOKENS):
        return True
    tokens = _kind_tokens(fact_kind)
    if tokens & {"text", "cadtext", "mtext"} or "cad_text" in lowered:
        return True
    if record is not None:
        payload = _payload(record)
        extra = " ".join(
            str(payload.get(key) or "")
            for key in ("object_type", "kind", "dxf", "class", "record_kind")
        )
        extra_lowered = extra.casefold()
        if any(token in extra_lowered for token in _AXIS_FAMILY_TOKENS):
            return True
        if _kind_tokens(extra) & {"text", "cadtext", "mtext"} or "cad_text" in extra_lowered:
            return True
    return False


def _index_get_many(index: Any, record_ids: Sequence[str]) -> list[Any]:
    if index is None or not record_ids:
        return [None] * len(record_ids)
    getter = getattr(index, "get_many", None)
    if callable(getter):
        return list(getter(record_ids))
    return [index.get(item) for item in record_ids]


def _payload(record: Mapping[str, Any]) -> Mapping[str, Any]:
    value = record.get("value")
    if not isinstance(value, Mapping):
        return {}
    payload = value.get("payload")
    if isinstance(payload, Mapping):
        return payload
    return value


def _first_label(payload: Mapping[str, Any]) -> str:
    for key in _LABEL_KEYS:
        found = payload.get(key)
        if isinstance(found, (str, int, float)) and str(found).strip():
            return str(found).strip()
    return ""


def _kind_tokens(value: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", str(value or "").casefold()))


def _union_bbox(
    first: list[float] | tuple[float, ...] | None,
    second: tuple[float, float, float, float] | None,
) -> list[float] | None:
    if first is None:
        return list(second) if second is not None else None
    if second is None:
        return list(first)
    return [
        min(first[0], second[0]),
        min(first[1], second[1]),
        max(first[2], second[2]),
        max(first[3], second[3]),
    ]


def _union_many(
    boxes: list[tuple[float, float, float, float]],
) -> list[float] | None:
    merged: list[float] | None = None
    for box in boxes:
        merged = _union_bbox(merged, box)
    return merged


def _aggregate_source_revision(sources: list[dict[str, Any]]) -> str:
    hashes = sorted({
        str(item["record"].get("source_revision_hash") or "")
        for item in sources
        if str(item["record"].get("source_revision_hash") or "")
    })
    if hashes:
        return canonical_hash(hashes)
    return canonical_hash(sorted(item["source_ref"] for item in sources))


def _resolve_index(context: Any, bound_index: Any) -> Any:
    if context is not None and getattr(context, "index", None) is not None:
        return context.index
    return bound_index


def _context_scope(context: Any) -> RecordScope | None:
    if context is None:
        return None
    scope = getattr(context, "scope", None)
    if isinstance(scope, RecordScope):
        return scope
    action = getattr(context, "action", None)
    if action is not None and isinstance(getattr(action, "scope", None), RecordScope):
        return action.scope
    return None


def _read_scope(context: Any) -> RecordScope | None:
    """What read-only lookups filter by: the context's ``read_scope`` when set, else its scope.

    Only its project and drawing are used.
    """

    read_scope = getattr(context, "read_scope", None)
    return read_scope if isinstance(read_scope, RecordScope) else _context_scope(context)


def _record_scope(record: Mapping[str, Any]) -> RecordScope:
    return RecordScope.from_record(record["scope"])


__all__ = [
    "AXIS_SNAP_TOL_MM",
    "LABEL_MATCH_TOL_MM",
    "SEARCH_TEXT_MAX_ITEMS",
    "AXIS_EMPTY_RECOVERY",
    "assemble_axis_grid",
    "cad_entity_key",
    "extract_executors",
    "is_axis_source_kind",
    "make_axis_grid_executor",
    "make_search_text_executor",
    "register_extract_capabilities",
]
