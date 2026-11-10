"""Read-only selection resolver: handle / bbox / building_object_id → Ledger.

Two-hop index: handle ∈ GroundFact.value.handles (or cad_entities) →
GeometryBinding.geometry_fact_refs → CanonicalObjectRevision.

3D pick uses building_object_id beside handle. Match Ledger via
compiler_object_id / stable_key suffix / property compiler_object_id.

Compiler building-model objects are not parameter-card sources. They only
annotate type_not_committed for policy-excluded types (Beam*/Wall*).
Mapped types (column/Door/Window/Opening) must resolve from Ledger.

Frontend never writes fact_ref / revision_ref.
"""

from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from cdm_ir.capabilities.paging import (
    SELECTION_DEFAULT_LIMIT as DEFAULT_LIMIT,
    SELECTION_MAX_LIMIT as MAX_LIMIT,
)
from cdm_ir.ground.models import GroundFact
from cdm_ir.vnext.logging_setup import emit_trace, trace_enabled
HANDLE_RE = re.compile(r"^[0-9A-Fa-f]{3,12}$")
NOT_COMMITTED_MAPPED = frozenset({"beam", "wall"})
NOT_COMMITTED_COMPILER_PREFIXES = ("Beam", "Wall")
LEDGER_REQUIRED_MAPPED = frozenset({"column", "Door", "Window", "Opening"})
# CH-2 owns the final GroundFact.fact_kind. Keep this set overridable.
GEOMETRY_FACT_KINDS = frozenset({
    "cad_geometry_profile",
    "cad_entity",
    "geometry_bbox",
    "geometry",
    "profile",
})
SOURCE_LEDGER = "ledger"
SOURCE_COMPILER = "compiler_preview"
SOURCE_GROUND = "ground_fact"

# Facts that may answer a pick directly when no committed revision cites the
# handle. They stay observations: hits carry preview + fact_ref, never a
# revision ref, so nothing here widens Commit Engine authority.
GROUND_DISPLAY_FACT_KINDS = frozenset({
    "axis_source",
    "axis_member",
    "axis_grid",
    "annotation_group",
    "pingfa_mark",
    "index_link",
    "schedule_row",
})
GROUND_DISPLAY_TYPE_BY_KIND = {
    "axis_source": "axis",
    "axis_member": "axis",
    "axis_grid": "axis_grid",
    "annotation_group": "annotation_group",
    "pingfa_mark": "pingfa_mark",
    "index_link": "index_link",
    "schedule_row": "schedule_row",
}
# Axis lines have zero-width bboxes; clicks on collinear extension strokes
# land near, not on, the fact bbox. Keep well under half a typical grid bay.
GROUND_POINT_TOLERANCE = 2000.0
# Perpendicular slop around a zero-width axis line. 400 mm is enough for a
# thick CAD stroke / pick jitter, and well under typical annotation/column
# offsets (~900 mm+). The old combined 2000 mm box distance treated a click
# 936 mm beside axis 1 as an axis hit.
GROUND_AXIS_PERP_TOLERANCE = 400.0
# An axis line has no thickness, and the desktop rounds pick coordinates to
# two decimals, so a zero-width box can sit 5e-3 mm off its own fact's box and
# fail an exact-equality intersection. 1e-2 mm absorbs that rounding and stays
# orders of magnitude below any real member spacing. Applied only where a pick
# is matched; boxes_intersect stays exact for its other callers.
GROUND_DEGENERATE_BOX_TOLERANCE = 0.01
# Whole-grid summaries cover the sheet, so every click would "hit" them.
# They may only match an explicit handle, never adopt a point or region.
GROUND_ANCHOR_ONLY_FACT_KINDS = frozenset({"axis_grid"})
# Point-tolerance adoption exists to catch collinear axis extension strokes.
# axis_member envelopes on production data span the sheet — a stray click
# would always sit inside them. Annotation-family facts must not ride it
# either: a click near a note bbox would otherwise answer as an axis.
# They match an exact handle, or (with a bbox) a box-select intersection.
GROUND_POINT_ADOPT_FACT_KINDS = frozenset({"axis_source"})
_AXIS_DISPLAY_KINDS = frozenset({"axis_source", "axis_member", "axis_grid"})
# Member-specific annotations (pingfa marks, schedule rows) outrank grouping
# and cross-sheet pointer facts: when one text entity is cited by several
# fact kinds, the one carrying member parameters answers first.
GROUND_KIND_RANK = {
    "axis_source": 0,
    "axis_member": 1,
    "axis_grid": 2,
    "pingfa_mark": 3,
    "schedule_row": 4,
    "annotation_group": 5,
    "index_link": 6,
}
_AXIS_PREVIEW_KEYS = (
    "label",
    "family",
    "orientation",
    "direction",
    "spacing",
    "unit",
    "drawing_id",
    "bbox",
    # Whether the name was read out of an index bubble or worked out from
    # where the line sits, and which circle and text it was read from. A
    # caller comparing a drawing against a method statement has to be able to
    # tell one from the other, and the preview is all it sees.
    "label_status",
    "label_source",
)
_AXIS_GRID_PREVIEW_KEYS = (
    "labels",
    "count",
    "bbox",
    "drawing_id",
)
GROUND_PREVIEW_VALUE_KEYS: Mapping[str, tuple[str, ...]] = {
    "axis_source": _AXIS_PREVIEW_KEYS,
    "axis_member": _AXIS_PREVIEW_KEYS,
    "axis_grid": _AXIS_GRID_PREVIEW_KEYS,
    "annotation_group": (
        "annotation_id",
        "kind",
        "value",
        "status",
        "reason",
        "drawing_id",
    ),
    "pingfa_mark": (
        "mark",
        "member_kind",
        "section_mm",
        "span_count",
        "cantilever",
        "placement",
        "state",
        "reason",
        "source_text",
        "drawing_id",
    ),
    "index_link": (
        "bubble_id",
        "mark",
        "source_drawing",
        "discipline",
        "status",
        "reason",
    ),
    "schedule_row": (
        "kind",
        "mark",
        "section",
        "elevation_range",
        "rebar_text",
        "drawing_id",
    ),
}
NOTE_GROUND_NOT_COMMITTED = "ground_fact_only:not_committed"
# A grid line is drawn as several collinear strokes and only one of them is
# cited by a fact. Clicking any of the others asks about a handle no fact
# carries, and the click position is what identifies the line. Said out loud
# so the answer is never read as being about the entity that was clicked.
NOTE_POINT_ADOPTED = "click_position"
# Handle match, then box intersection, then the click point.
_MATCH_RANK_POINT_ADOPTED = 2
HINT_GROUND_HITS = "hint=ground_fact_hits_have_no_object_card"
HINT_HANDLE_NOT_FOUND = "hint=requested_handle_not_found_hits_are_region_neighbours"
HINT_HANDLE_ADOPTED_BY_POINT = (
    "hint=requested_handle_not_found_answer_adopted_from_click_position"
)
HINT_HANDLE_SPANS_DRAWINGS = "hint=handle_matches_several_drawings_and_nothing_says_which"

# Grid-intersection adoption: a pick on an unbound member outline (e.g. a
# column outline on a beam-schedule sheet whose entities no fact cites) is
# located by the nearest axis intersection and linked to the committed
# Ledger object through the building model's grid_location. First wave
# adopts ColumnRun only: columns sit on (or near) intersections, while
# beams and slabs span between them, so adopting those from a single click
# would routinely collect the wrong member.
GRID_ADOPT_COMPILER_TYPES = frozenset({"ColumnRun"})
# Both axis distances must be within this paper-space distance for the
# click to count as "at" an intersection. Sized for column outlines: half
# a typical 400-600 section plus mark offsets, well under half a grid bay.
GRID_ADOPT_TOLERANCE = 1500.0
# Several runs can share one intersection key at different grid offsets
# (observed spacing >= 1.3 m). The click offset from the intersection must
# match a run offset closer than half that spacing, so a click on one
# column can never adopt its neighbour.
GRID_ADOPT_OFFSET_TOLERANCE = 650.0
NOTE_GRID_ADOPTED = "grid_intersection"

MISS_NO_SELECTION = "no_selection"
MISS_NOT_FOUND = "not_found"
MISS_TYPE_NOT_COMMITTED = "type_not_committed"
MISS_EMPTY_REGION = "empty_region"
MISS_CROSS_PROJECT = "cross_project"
HINT_POINT_REQUIRES_ANCHOR = "hint=point_requires_handle_or_bbox"


@dataclass(frozen=True, slots=True)
class SelectionQuery:
    handle: str = ""
    object_id: str = ""
    bbox: tuple[float, float, float, float] | None = None
    drawing_id: str = ""
    project_ref: str = ""
    limit: int = DEFAULT_LIMIT
    building_object_ids: tuple[str, ...] = ()
    point: tuple[float, float] | None = None
    # True when ``drawing_id`` was filled in from the open sheet rather than
    # named by the caller. An inferred sheet orders the hits but must not
    # discard the others: the caller never said the answer lives there.
    drawing_inferred: bool = False


@dataclass(frozen=True, slots=True)
class SelectionHit:
    object_revision_ref: str
    stable_key: str
    mapped_type: str
    handle: str
    cad_entity: str
    source: str
    bbox: list[float] | None = None
    preview: dict[str, Any] = field(default_factory=dict)
    miss_note: str = ""
    role: str = "primary"
    layer: str = ""

    def as_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "object_revision_ref": self.object_revision_ref,
            "stable_key": self.stable_key,
            "mapped_type": self.mapped_type,
            "handle": self.handle,
            "cad_entity": self.cad_entity,
            "source": self.source,
            "role": self.role,
        }
        if self.bbox is not None:
            payload["bbox"] = list(self.bbox)
        if self.preview:
            payload["preview"] = dict(self.preview)
        if self.miss_note:
            payload["miss_note"] = self.miss_note
        if self.layer:
            payload["layer"] = self.layer
        return payload


@dataclass(frozen=True, slots=True)
class SelectionResolveResult:
    status: str
    hits: tuple[SelectionHit, ...]
    truncated: bool
    limit: int
    miss_reason: str = ""
    warning: str = ""

    def as_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "status": self.status,
            "hits": [item.as_dict() for item in self.hits],
            "truncated": self.truncated,
            "limit": self.limit,
        }
        if self.miss_reason:
            payload["miss_reason"] = self.miss_reason
        if self.warning:
            payload["warning"] = self.warning
        return payload


def clamp_limit(raw: Any) -> int:
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_LIMIT
    if value < 1:
        return DEFAULT_LIMIT
    return min(value, MAX_LIMIT)


def normalize_handle(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if text.lower().startswith("cad-entity:"):
        text = text.split(":")[-1]
    elif text.lower().startswith("cad:"):
        text = text.split(":", 1)[1]
    handle = text.strip()
    if HANDLE_RE.fullmatch(handle):
        return handle.upper()
    return ""


def cad_entity_id(drawing_id: str, handle: str) -> str:
    drawing = str(drawing_id or "").strip()
    token = normalize_handle(handle)
    if drawing and token:
        return f"cad-entity:{drawing}:{token}"
    if token:
        return f"cad:{token}"
    return ""


def handles_from_value(value: Any) -> list[str]:
    handles: list[str] = []
    seen: set[str] = set()

    def _add(raw: Any) -> None:
        handle = normalize_handle(raw)
        if handle and handle not in seen:
            seen.add(handle)
            handles.append(handle)

    if isinstance(value, Mapping):
        for item in value.get("handles") or ():
            _add(item)
        for item in value.get("cad_entities") or ():
            _add(item)
        for item in value.get("compiler_evidence_refs") or ():
            _add(item)
        _add(value.get("handle"))
    elif isinstance(value, (list, tuple)):
        for item in value:
            _add(item)
    else:
        _add(value)
    return handles


def bbox_from_value(value: Any) -> tuple[float, float, float, float] | None:
    if not isinstance(value, Mapping):
        return None
    for key in ("bbox", "geometry_bbox", "envelope", "aabb"):
        box = _as_bbox(value.get(key))
        if box is not None:
            return box
    geometry = value.get("geometry")
    if isinstance(geometry, Mapping):
        return _as_bbox(geometry.get("bbox") or geometry.get("envelope"))
    return None


def boxes_intersect(
    first: tuple[float, float, float, float],
    second: tuple[float, float, float, float],
) -> bool:
    return not (
        first[2] < second[0]
        or second[2] < first[0]
        or first[3] < second[1]
        or second[3] < first[1]
    )


def normalize_building_object_ids(value: Any) -> tuple[str, ...]:
    if isinstance(value, str):
        text = value.strip()
        return (text,) if text else ()
    if not isinstance(value, (list, tuple)):
        return ()
    seen: set[str] = set()
    ids: list[str] = []
    for item in value:
        text = str(item or "").strip()
        if text and text not in seen:
            seen.add(text)
            ids.append(text)
    return tuple(ids)


def query_from_snapshot(
    snapshot: Mapping[str, Any] | None,
    *,
    handle: str = "",
    object_id: str = "",
    bbox: Mapping[str, Any] | None = None,
    limit: Any = DEFAULT_LIMIT,
    project_ref: str = "",
    building_object_id: str = "",
    building_object_ids: Sequence[Any] | None = None,
    point: Mapping[str, Any] | Sequence[Any] | None = None,
) -> SelectionQuery | None:
    token = normalize_handle(handle) or normalize_handle(object_id)
    drawing = ""
    if str(object_id or "").lower().startswith("cad-entity:"):
        parts = str(object_id).split(":")
        if len(parts) >= 3:
            drawing = parts[1]
    box = _as_bbox(bbox) if bbox is not None else None
    if bbox and isinstance(bbox, Mapping):
        drawing = drawing or str(bbox.get("drawing_id") or "").strip()
    explicit_ids = normalize_building_object_ids(building_object_id)
    if building_object_ids is not None:
        extra = normalize_building_object_ids(building_object_ids)
        explicit_ids = tuple(dict.fromkeys(explicit_ids + extra))
    click = _as_point(point)
    if token or box is not None or explicit_ids or click:
        # Models often echo just the picked handle (per the selection hint)
        # without the drawing. When it matches the snapshot's active pick, inherit
        # that pick's drawing and bbox-center anchor so drawing-scoped
        # resolution levels (grid adoption, ground display) still engage.
        if token and isinstance(snapshot, Mapping):
            active = snapshot.get("active_object")
            if (
                isinstance(active, Mapping)
                and token == normalize_handle(active.get("handle"))
            ):
                drawing = drawing or str(active.get("drawing_id") or "").strip()
                if click is None:
                    click = _active_pick_anchor(active)
        # Asking about something other than the active pick leaves no drawing
        # to inherit, and an unscoped handle resolves against every sheet that
        # reuses it. Fall back to the open sheet, but mark it inferred so it
        # only orders the hits.
        inferred = False
        if not drawing and isinstance(snapshot, Mapping):
            drawing = str(snapshot.get("drawing_id") or "").strip()
            inferred = bool(drawing)
        return SelectionQuery(
            handle=token,
            object_id=str(object_id or "").strip(),
            bbox=box,
            drawing_id=drawing,
            project_ref=project_ref,
            limit=clamp_limit(limit),
            building_object_ids=explicit_ids,
            point=click,
            drawing_inferred=inferred,
        )
    if not isinstance(snapshot, Mapping):
        return None
    active = snapshot.get("active_object")
    if isinstance(active, Mapping):
        token = normalize_handle(active.get("handle")) or normalize_handle(
            active.get("object_id")
        )
        drawing = str(active.get("drawing_id") or "").strip()
        ids = normalize_building_object_ids(active.get("building_object_ids"))
        if not ids:
            ids = normalize_building_object_ids(active.get("building_object_id"))
        if token or ids:
            if click is None:
                click = _active_pick_anchor(active)
            return SelectionQuery(
                handle=token,
                object_id=str(active.get("object_id") or "").strip(),
                drawing_id=drawing,
                project_ref=project_ref,
                limit=clamp_limit(limit),
                building_object_ids=ids,
                point=click,
            )
    region = snapshot.get("selection_region")
    if isinstance(region, Mapping):
        box = _as_bbox(region)
        if box is not None:
            return SelectionQuery(
                bbox=box,
                drawing_id=str(region.get("drawing_id") or "").strip(),
                project_ref=project_ref,
                limit=clamp_limit(limit),
            )
    return None


def resolve_selection(
    query: SelectionQuery,
    *,
    facts: Sequence[Any] = (),
    objects: Sequence[Any] = (),
    bindings: Sequence[Any] = (),
    compiler_objects: Sequence[Mapping[str, Any]] = (),
) -> SelectionResolveResult:
    """Observability wrapper (phase 3): one TRACE summary per resolve call.

    Per-tier records come from _resolve_selection_impl; everything is behind
    the "selection" switch, off by default with an isEnabledFor short-circuit.
    """

    if not trace_enabled("selection"):
        return _resolve_selection_impl(
            query, facts=facts, objects=objects, bindings=bindings,
            compiler_objects=compiler_objects,
        )
    started = time.perf_counter()
    result = _resolve_selection_impl(
        query, facts=facts, objects=objects, bindings=bindings,
        compiler_objects=compiler_objects,
    )
    primary = next((hit for hit in result.hits if hit.role == "primary"), None)
    emit_trace(
        "selection", "resolve",
        query={
            "handle": query.handle or None,
            "drawing_id": query.drawing_id or None,
            "point": list(query.point) if query.point is not None else None,
            "bbox": list(query.bbox) if query.bbox is not None else None,
            "building_object_ids": len(query.building_object_ids),
        },
        status=result.status,
        miss_reason=result.miss_reason or None,
        warning=result.warning or None,
        hits=len(result.hits),
        primary={
            "stable_key": primary.stable_key,
            "mapped_type": primary.mapped_type,
            "source": primary.source,
            "adopted_via": primary.preview.get("adopted_via"),
        } if primary else None,
        duration_ms=round((time.perf_counter() - started) * 1000.0, 2),
    )
    return result


def _resolve_selection_impl(
    query: SelectionQuery,
    *,
    facts: Sequence[Any] = (),
    objects: Sequence[Any] = (),
    bindings: Sequence[Any] = (),
    compiler_objects: Sequence[Mapping[str, Any]] = (),
) -> SelectionResolveResult:
    limit = clamp_limit(query.limit)
    if (
        query.bbox is None
        and not query.handle
        and not query.building_object_ids
    ):
        warning = HINT_POINT_REQUIRES_ANCHOR if query.point is not None else ""
        return SelectionResolveResult(
            status="empty",
            hits=(),
            truncated=False,
            limit=limit,
            miss_reason=MISS_NO_SELECTION,
            warning=warning,
        )

    trace = trace_enabled("selection")
    ledger_hits = _resolve_ledger(query, facts, objects, bindings)
    if trace:
        emit_trace(
            "selection", "tier", tier="ledger", hits=len(ledger_hits),
            outcome="hit" if ledger_hits else "miss:no_committed_object",
        )
    if ledger_hits:
        region = (
            query.bbox
            if query.bbox is not None
            and not query.handle
            and not query.building_object_ids
            else None
        )
        result = _finish(ledger_hits, limit, point=query.point, region=region)
        return _append_related(
            result,
            _schedule_rows_for_marks(facts, _column_marks(result.hits), query),
        )

    # An explicit pick of an axis entity is a ground observation, not a
    # nearby column. Grid adoption stays for unbound member outlines
    # (handles that no axis fact cites).
    adopted = (
        []
        if _query_handle_is_axis(query, facts)
        else _resolve_grid_adoption(query, facts, objects, compiler_objects)
    )
    ground_hits = _resolve_ground_display(query, facts)
    if trace:
        emit_trace(
            "selection", "tier", tier="grid_adoption", hits=len(adopted),
            outcome="hit" if adopted else "miss:no_intersection_within_tolerance",
        )
        emit_trace(
            "selection", "tier", tier="ground_fallback", hits=len(ground_hits),
            outcome="hit" if ground_hits else "miss:no_display_fact",
        )
    if adopted:
        combined: list[SelectionHit] = []
        seen_keys: set[str] = set()
        for hit in [
            *adopted,
            *_schedule_rows_for_marks(facts, _column_marks(adopted), query),
            *ground_hits,
        ]:
            key = hit.stable_key or hit.object_revision_ref
            if key in seen_keys:
                continue
            seen_keys.add(key)
            combined.append(hit)
        truncated = len(combined) > limit
        clipped = tuple(
            _with_role(hit, "primary" if index == 0 else "related", _hit_layer(hit))
            for index, hit in enumerate(combined[:limit])
        )
        return SelectionResolveResult(
            status="ok",
            hits=clipped,
            truncated=truncated,
            limit=limit,
            warning=(
                HINT_GROUND_HITS
                if any(item.source == SOURCE_GROUND for item in clipped)
                else ""
            ),
        )
    if ground_hits:
        truncated = len(ground_hits) > limit
        taken = ground_hits[:limit]
        # Region neighbours standing in for a handle that matched nothing are
        # nobody's primary. The caller asked about an entity that is absent,
        # so promoting the nearest one restates a substitution as an answer --
        # the warning says it in prose, this says it in the payload.
        #
        # A line adopted from the click position is the other case: the handle
        # is genuinely absent, but the cursor names the answer rather than
        # standing in for it. Demoting it too left a pick on a grid line with
        # no primary at all, which is the missing parameter card users report.
        substituted = (
            _handle_was_substituted(query, taken)
            and not _leads_by_click_position(taken)
        )
        clipped = tuple(
            _with_role(
                hit,
                "related" if substituted or index else "primary",
                _hit_layer(hit),
            )
            for index, hit in enumerate(taken)
        )
        return SelectionResolveResult(
            status="ok",
            hits=clipped,
            truncated=truncated,
            limit=limit,
            warning=_ground_warning(query, clipped),
        )

    committed_block = _compiler_not_committed_note(query, compiler_objects)
    if committed_block:
        return SelectionResolveResult(
            status="empty",
            hits=(),
            truncated=False,
            limit=limit,
            miss_reason=MISS_TYPE_NOT_COMMITTED,
            warning=committed_block,
        )
    if query.bbox is not None and not query.handle and not query.building_object_ids:
        return SelectionResolveResult(
            status="empty",
            hits=(),
            truncated=False,
            limit=limit,
            miss_reason=MISS_EMPTY_REGION,
        )
    return SelectionResolveResult(
        status="empty",
        hits=(),
        truncated=False,
        limit=limit,
        miss_reason=MISS_NOT_FOUND,
    )


def load_compiler_objects(compiler_outputs_dir: str | Path | None) -> list[dict[str, Any]]:
    if not compiler_outputs_dir:
        return []
    root = Path(compiler_outputs_dir)
    path = root / "building-model" / "building_objects.jsonl"
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if not text:
            continue
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            rows.append(payload)
    return rows


_SOURCE_CACHE_LOCK = threading.Lock()
_SOURCE_CACHE: dict[
    str, tuple[tuple[int, ...], tuple[Any, ...], tuple[Any, ...], tuple[Any, ...]]
] = {}
_SOURCE_BUILD_LOCKS: dict[str, threading.Lock] = {}


def _source_build_lock(cache_key: str) -> threading.Lock:
    with _SOURCE_CACHE_LOCK:
        lock = _SOURCE_BUILD_LOCKS.get(cache_key)
        if lock is None:
            lock = threading.Lock()
            _SOURCE_BUILD_LOCKS[cache_key] = lock
        return lock


def commits_fingerprint(commits_dir: str | Path | None) -> tuple[int, int]:
    """Invalidate resolve sources when commit bundles appear or change.

    Key is (json file count, latest mtime_ns) of ``commits/complete`` when
    present, otherwise the commits directory itself.
    """

    if not commits_dir:
        return (0, 0)
    root = Path(commits_dir)
    complete = root / "complete"
    target = complete if complete.is_dir() else root
    if not target.is_dir():
        return (0, 0)
    count = 0
    latest = 0
    try:
        entries = target.iterdir()
    except OSError:
        return (0, 0)
    for path in entries:
        if path.suffix.lower() != ".json" or not path.is_file():
            continue
        count += 1
        try:
            latest = max(latest, path.stat().st_mtime_ns)
        except OSError:
            continue
    return (count, latest)


def _store_signature(store: Any) -> tuple[int, int]:
    """(mtime_ns, size) of an append-only store's stream, or (0, 0)."""

    version = getattr(store, "version", None)
    signature = version() if callable(version) else None
    if not isinstance(signature, tuple) or len(signature) != 2:
        return (0, 0)
    try:
        return (int(signature[0]), int(signature[1]))
    except (TypeError, ValueError):
        return (0, 0)


def resolve_sources_fingerprint(
    view_service: Any, commits_dir: str | Path | None
) -> tuple[int, ...]:
    """Every stream ``collect_resolve_sources`` reads, as one comparable key.

    Keying the cache on the commit bundles alone meant a project that had never
    committed sat at (0, 0) forever: facts appended to Ground after boot were
    invisible to the live service until it was restarted, so a click resolved
    against whatever the warmup happened to read. Ground, Ledger and Governance
    are all read on the same pass and all of them move without a commit.
    """

    return (
        *commits_fingerprint(commits_dir),
        *_store_signature(getattr(view_service, "ground_store", None)),
        *_store_signature(getattr(view_service, "ledger_store", None)),
        *_store_signature(getattr(view_service, "governance_store", None)),
    )


def clear_resolve_source_cache() -> None:
    with _SOURCE_CACHE_LOCK:
        _SOURCE_CACHE.clear()


def warmup_resolve_sources(
    view_service: Any,
    *,
    commits_dir: str | Path | None = None,
    project_ref: str = "",
) -> tuple[int, int, int]:
    """Populate Ledger record cache and the resolve source index.

    Intended for a background thread after project open/refresh so the
    first user click hits the warm path.
    """

    ledger = getattr(view_service, "ledger_store", None)
    if ledger is not None:
        list(ledger.iter_records())
    facts, objects, bindings = load_resolve_sources(
        view_service,
        commits_dir=commits_dir,
        project_ref=project_ref,
    )
    return (len(facts), len(objects), len(bindings))


def load_resolve_sources(
    view_service: Any,
    *,
    commits_dir: str | Path | None = None,
    project_ref: str = "",
) -> tuple[list[Any], list[Any], list[Any]]:
    """Session-level hot cache of facts / slim objects / bindings.

    First call builds the index. Later calls reuse it until any stream the
    build read moves -- the commit bundles, Ground, the Ledger or Governance.
    Builds are single-flight per cache key: a resolve request racing the boot
    warmup waits for the in-progress build instead of duplicating a full
    Ledger/Ground collect (which made both miss their budgets).
    """

    if view_service is None:
        return [], [], []
    bundle_root = commits_dir
    if bundle_root is None:
        ledger = getattr(view_service, "ledger_store", None)
        bundle_root = getattr(ledger, "bundle_root", None)
    fingerprint = resolve_sources_fingerprint(view_service, bundle_root)
    cache_key = str(project_ref or getattr(view_service, "project_ref", "") or id(view_service))
    with _SOURCE_CACHE_LOCK:
        hit = _SOURCE_CACHE.get(cache_key)
        if hit is not None and hit[0] == fingerprint:
            return list(hit[1]), list(hit[2]), list(hit[3])
    with _source_build_lock(cache_key):
        with _SOURCE_CACHE_LOCK:
            hit = _SOURCE_CACHE.get(cache_key)
            if hit is not None and hit[0] == fingerprint:
                return list(hit[1]), list(hit[2]), list(hit[3])
        facts, objects, bindings = collect_resolve_sources(view_service)
        with _SOURCE_CACHE_LOCK:
            _SOURCE_CACHE[cache_key] = (
                fingerprint,
                tuple(facts),
                tuple(objects),
                tuple(bindings),
            )
    return facts, objects, bindings


def _latest_ground_revisions(records: Iterable[Any]) -> list[Any]:
    """Keep the newest revision of every fact and leave the history behind.

    Ground is append-only, so a corrected reading sits in the same file as the
    reading it corrects. Matching ran over every revision and only compared
    revision numbers between facts that had *already* matched, so a withdrawn
    fact -- which drops the geometry a pick matches on, that being the whole
    point -- never got the chance to shadow the revision it withdrew, and the
    superseded reading kept answering clicks.
    """

    newest: dict[str, tuple[int, int, Any]] = {}
    passthrough: list[tuple[int, Any]] = []
    for order, item in enumerate(records):
        key = _ground_stable_key(item)
        if not key:
            passthrough.append((order, item))
            continue
        revision = _fact_revision(item)
        current = newest.get(key)
        if current is not None and current[0] >= revision:
            continue
        newest[key] = (revision, order, item)
    ordered = [(order, item) for _revision, order, item in newest.values()]
    ordered.extend(passthrough)
    ordered.sort(key=lambda pair: pair[0])
    return [item for _order, item in ordered]


def collect_resolve_sources(view_service: Any) -> tuple[list[Any], list[Any], list[Any]]:
    """One-pass Ledger/Ground collect. Does not call browse_objects()."""

    from cdm_ir.governance.models import Decision
    from cdm_ir.kernel.contracts import RecordStatus
    from cdm_ir.ledger.models import CanonicalObjectRevision, GeometryBinding

    facts: list[Any] = []
    ground = getattr(view_service, "ground_store", None)
    if ground is not None:
        facts = _latest_ground_revisions(ground.iter_records())

    ledger = getattr(view_service, "ledger_store", None)
    if ledger is None:
        browse = getattr(view_service, "browse_objects", None)
        objects = list(browse() or ()) if callable(browse) else []
        return facts, objects, []

    decisions: dict[str, Any] = {}
    governance = getattr(view_service, "governance_store", None)
    if governance is not None:
        for item in governance.iter_records():
            if isinstance(item, Decision):
                ref = str(getattr(item, "record_id", "") or "")
                if ref:
                    decisions[ref] = item

    latest: dict[str, Any] = {}
    bindings: list[Any] = []
    for item in ledger.iter_records():
        if isinstance(item, GeometryBinding):
            bindings.append(item)
            continue
        if not isinstance(item, CanonicalObjectRevision):
            continue
        if item.status is not RecordStatus.COMMITTED or not item.commit_receipt_ref:
            continue
        refs = tuple(item.decision_refs or ())
        if not refs:
            continue
        if not all(
            ref in decisions
            and decisions[ref].outcome == "accepted"
            and decisions[ref].commit_receipt_ref == item.commit_receipt_ref
            for ref in refs
        ):
            continue
        previous = latest.get(item.stable_key)
        if previous is None or item.revision > previous.revision:
            latest[item.stable_key] = item
    objects = [latest[key] for key in sorted(latest)]
    return facts, objects, bindings


def _resolve_ledger(
    query: SelectionQuery,
    facts: Sequence[Any],
    objects: Sequence[Any],
    bindings: Sequence[Any] = (),
) -> list[SelectionHit]:
    fact_by_ref = {_fact_ref(item): item for item in facts if _fact_ref(item)}
    binding_by_ref = {_fact_ref(item): item for item in bindings if _fact_ref(item)}
    handle_facts: dict[str, list[Any]] = {}
    for fact in facts:
        if query.project_ref and not _scope_matches(fact, query.project_ref):
            continue
        for handle in handles_from_value(_fact_value(fact)):
            handle_facts.setdefault(handle, []).append(fact)

    hits: list[SelectionHit] = []
    seen: set[str] = set()
    for obj in objects:
        if query.project_ref and not _scope_matches(obj, query.project_ref):
            continue
        revision = _object_revision_ref(obj)
        if not revision or revision in seen:
            continue
        fact_refs = _expand_geometry_refs(_geometry_refs(obj), binding_by_ref)
        bound_facts = [fact_by_ref[ref] for ref in fact_refs if ref in fact_by_ref]
        matched_handle = ""
        matched_box = None
        if query.building_object_ids and _object_matches_building_ids(
            obj, query.building_object_ids
        ):
            if bound_facts:
                handles = handles_from_value(_fact_value(bound_facts[0]))
                matched_handle = handles[0] if handles else ""
                matched_box = bbox_from_value(_fact_value(bound_facts[0]))
        elif query.handle:
            if not bound_facts:
                continue
            ranked = _rank_handle_facts(bound_facts, query.handle, query.drawing_id)
            if not ranked:
                continue
            matched_handle = query.handle
            matched_box = bbox_from_value(_fact_value(ranked[0]))
        elif query.bbox is not None:
            if not bound_facts:
                continue
            ranked = _rank_bbox_facts(bound_facts, query.bbox, query.drawing_id)
            if not ranked:
                continue
            handles = handles_from_value(_fact_value(ranked[0]))
            matched_handle = handles[0] if handles else ""
            matched_box = bbox_from_value(_fact_value(ranked[0]))
        else:
            continue
        mapped = _mapped_type(obj)
        seen.add(revision)
        hits.append(
            SelectionHit(
                object_revision_ref=revision,
                stable_key=_stable_key(obj),
                mapped_type=mapped,
                handle=matched_handle,
                cad_entity=cad_entity_id(query.drawing_id, matched_handle),
                source=SOURCE_LEDGER,
                bbox=list(matched_box) if matched_box else None,
                preview=_object_preview(obj),
            )
        )
    if query.handle and not hits:
        # Handle matched a fact but no accepted revision cited it.
        orphan = handle_facts.get(query.handle) or ()
        if orphan and query.project_ref and any(
            not _scope_matches(item, query.project_ref) for item in orphan
        ):
            return []
    return hits


def _resolve_ground_display(
    query: SelectionQuery,
    facts: Sequence[Any],
) -> list[SelectionHit]:
    """Answer a pick from displayable Ground facts when the Ledger is silent.

    Handle match wins; a box select adopts facts with intersecting bboxes;
    a click point may adopt an axis_source line when the perpendicular
    distance is within GROUND_AXIS_PERP_TOLERANCE and the along-segment
    overflow is within GROUND_POINT_TOLERANCE. Adopted lines are ordered by
    perpendicular distance, so the line under the cursor answers first.
    Hits carry no revision ref: they are observations, not objects.
    """

    skip_axis_point_adopt = _handle_matches_non_axis_display(query, facts)
    anchor = _query_anchor_point(query)
    pick_box = _tolerant_box(query.bbox) if query.bbox is not None else None
    best_by_key: dict[
        str, tuple[tuple[int, int, int, float, float], int, Any, str]
    ] = {}
    for fact in facts:
        kind = _fact_kind(fact)
        if kind not in GROUND_DISPLAY_FACT_KINDS:
            continue
        if query.project_ref and not _scope_matches(fact, query.project_ref):
            continue
        own_drawings = _fact_pick_drawings(fact)
        pick_drawings = own_drawings or _fact_drawings(fact)
        if (
            query.drawing_id
            and not query.drawing_inferred
            and pick_drawings
            and query.drawing_id not in pick_drawings
        ):
            continue
        # A fact that cannot name its own drawing survives on provenance
        # alone, but never outranks one that positively belongs to the
        # queried sheet.
        drawing_rank = 0 if (
            not query.drawing_id or query.drawing_id in own_drawings
        ) else 1
        value = _fact_value(fact)
        handles = _ground_fact_handles(value)
        box = bbox_from_value(value)
        kind_rank = GROUND_KIND_RANK.get(kind, 9)
        anchor_only = kind in GROUND_ANCHOR_ONLY_FACT_KINDS
        distance = 0.0
        overflow = 0.0
        if query.handle and query.handle in handles:
            match_rank = 0
            matched_handle = query.handle
            # Shared CAD handles repeat across sheets. When the model omits
            # drawing_id, rank by click-to-bbox distance so the sheet under
            # the cursor wins over alphabetical stable_key order.
            if anchor is not None and box is not None:
                distance = _point_to_box_distance(anchor, box)
        elif anchor_only:
            continue
        elif pick_box is not None and box is not None and boxes_intersect(
            pick_box, _tolerant_box(box)
        ):
            match_rank = 1
            matched_handle = handles[0] if handles else ""
            # Everything the pick crosses lands here; rank by how closely the
            # candidate matches the picked box so a sheet-wide axis cannot
            # outrank the line actually under the cursor.
            distance = _box_fit_distance(query.bbox, box)
        elif (
            query.point is not None
            and box is not None
            and kind in GROUND_POINT_ADOPT_FACT_KINDS
            and not skip_axis_point_adopt
        ):
            along, perp = _point_to_axis_distances(query.point, box)
            if (
                perp > GROUND_AXIS_PERP_TOLERANCE
                or along > GROUND_POINT_TOLERANCE
            ):
                continue
            # Rank by how far the click sits *beside* the line. Along-segment
            # overflow is zero for every axis whose extent covers the click, so
            # ranking on it alone leaves a whole sheet of axes tied at zero and
            # lets the stable_key hash pick the answer.
            distance = perp
            overflow = along
            match_rank = _MATCH_RANK_POINT_ADOPTED
            matched_handle = handles[0] if handles else ""
        else:
            continue
        stable = _ground_stable_key(fact)
        if not stable:
            continue
        rank = (drawing_rank, match_rank, kind_rank, distance, overflow)
        revision = _fact_revision(fact)
        previous = best_by_key.get(stable)
        if previous is not None and previous[1] >= revision:
            continue
        best_by_key[stable] = (rank, revision, fact, matched_handle)

    ranked = sorted(
        best_by_key.items(),
        key=lambda item: (item[1][0], item[0]),
    )
    hits: list[SelectionHit] = []
    for stable, (rank, _, fact, matched_handle) in ranked:
        kind = _fact_kind(fact)
        box = bbox_from_value(_fact_value(fact))
        preview = _ground_preview(fact, kind, facts)
        if rank[1] == _MATCH_RANK_POINT_ADOPTED:
            preview["adopted_via"] = NOTE_POINT_ADOPTED
        hits.append(
            SelectionHit(
                object_revision_ref="",
                stable_key=stable,
                mapped_type=GROUND_DISPLAY_TYPE_BY_KIND.get(kind, kind),
                handle=matched_handle,
                cad_entity=cad_entity_id(query.drawing_id, matched_handle),
                source=SOURCE_GROUND,
                bbox=list(box) if box else None,
                preview=preview,
                miss_note=NOTE_GROUND_NOT_COMMITTED,
            )
        )
    return hits


def _ground_warning(
    query: SelectionQuery,
    hits: Sequence[SelectionHit],
) -> str:
    """Say so when the pick answered with something other than the asked handle.

    A handle that matches nothing falls through to the region branch, which
    answers with whatever the picked box crosses. Each hit still names the
    handle it belongs to, but without this nothing states that the requested
    one is absent, so a caller reading the primary hit cannot tell it was
    substituted. The grid-adoption path needs no such note: it discloses
    position-based adoption through adopted_via.

    An absent handle whose answer came from the click point is disclosed too,
    but as what it is. Calling that a region neighbour would understate it: the
    line under the cursor is the answer, it just is not the entity whose handle
    was quoted, because a grid line is drawn as several collinear strokes and
    only one of them is cited.

    The last clause covers the opposite failure: the handle was found, on
    more sheets than one, with nothing in the call to say which was meant.
    """

    notes: list[str] = []
    if _handle_was_substituted(query, hits):
        where = f" on drawing {query.drawing_id}" if query.drawing_id else ""
        if _leads_by_click_position(hits):
            notes.append(
                f"{HINT_HANDLE_ADOPTED_BY_POINT} handle {query.handle} was not "
                f"found{where}; the answer is the line the click landed on."
            )
        else:
            notes.append(
                f"{HINT_HANDLE_NOT_FOUND} handle {query.handle} was not found{where}."
            )
    elif _handle_spans_drawings(query, hits):
        drawings = sorted({_hit_drawing(hit) for hit in hits} - {""})
        notes.append(
            f"{HINT_HANDLE_SPANS_DRAWINGS} handle {query.handle} exists on "
            f"{', '.join(drawings)} and the call named no drawing, box or "
            f"point, so which one leads is arbitrary."
        )
    notes.append(HINT_GROUND_HITS)
    return " ".join(notes)


def _handle_was_substituted(
    query: SelectionQuery,
    hits: Sequence[SelectionHit],
) -> bool:
    """True when a handle was asked for and no hit carries it."""

    return bool(query.handle) and not any(
        hit.handle == query.handle for hit in hits
    )


def _leads_by_click_position(hits: Sequence[SelectionHit]) -> bool:
    """True when the leading hit was located by where the user clicked."""

    return bool(hits) and (
        (hits[0].preview or {}).get("adopted_via") == NOTE_POINT_ADOPTED
    )


def _handle_spans_drawings(
    query: SelectionQuery,
    hits: Sequence[SelectionHit],
) -> bool:
    """True when a lone handle names entities on several sheets.

    Handles repeat across drawings, so ordering these hits has nothing to go
    on: no drawing was named, no box or point locates the click, and the
    inferred-drawing fallback found no snapshot to read. Whichever hit leads
    is then an artefact of the sort order, and nothing in the payload shows
    the caller that.
    """

    if not query.handle or query.drawing_id:
        return False
    if query.bbox is not None or query.point is not None:
        return False
    return len({_hit_drawing(hit) for hit in hits} - {""}) > 1


def _hit_drawing(hit: SelectionHit) -> str:
    """The drawing a hit sits on, from its preview or its cad entity id."""

    raw = str(hit.preview.get("drawing_id") or "").strip()
    if raw:
        return raw
    parts = hit.cad_entity.split(":")
    return parts[1].strip() if len(parts) >= 3 else ""


def _resolve_grid_adoption(
    query: SelectionQuery,
    facts: Sequence[Any],
    objects: Sequence[Any],
    compiler_objects: Sequence[Mapping[str, Any]],
) -> list[SelectionHit]:
    """Adopt the committed column at the axis intersection under the click.

    Runs only when the direct handle/bbox two-hop missed. The click must sit
    within GRID_ADOPT_TOLERANCE of one numeric-family (vertical) and one
    letter-family (horizontal) axis of the picked drawing; the intersection
    key (e.g. ``3-c``) selects building-model ColumnRuns via
    grid_location.intersection_ref, and the click offset from the
    intersection disambiguates runs sharing the key. Hits are committed
    Ledger revisions reached through compiler_object_id / segment_refs, so
    real parameter cards stay available and Commit Engine authority is
    untouched.
    """

    if not compiler_objects or not query.drawing_id:
        return []
    anchor = query.point
    if anchor is None and query.bbox is not None:
        anchor = (
            (query.bbox[0] + query.bbox[2]) / 2,
            (query.bbox[1] + query.bbox[3]) / 2,
        )
    if anchor is None:
        return []

    vertical: tuple[float, str, float] | None = None
    horizontal: tuple[float, str, float] | None = None
    for fact in facts:
        if _fact_kind(fact) != "axis_source":
            continue
        if query.project_ref and not _scope_matches(fact, query.project_ref):
            continue
        drawings = _fact_drawings(fact)
        if drawings and query.drawing_id not in drawings:
            continue
        value = _fact_value(fact)
        if not isinstance(value, Mapping):
            continue
        label = str(value.get("label") or "").strip()
        box = bbox_from_value(value)
        if not label or box is None:
            continue
        family = str(value.get("family") or "")
        if family == "numeric":
            position = (box[0] + box[2]) / 2
            distance = abs(anchor[0] - position)
            if vertical is None or distance < vertical[0]:
                vertical = (distance, label, position)
        elif family == "letter":
            position = (box[1] + box[3]) / 2
            distance = abs(anchor[1] - position)
            if horizontal is None or distance < horizontal[0]:
                horizontal = (distance, label, position)
    if vertical is None or horizontal is None:
        return []
    if vertical[0] > GRID_ADOPT_TOLERANCE or horizontal[0] > GRID_ADOPT_TOLERANCE:
        return []

    key = f"{vertical[1]}-{horizontal[1]}".lower()
    click_offset = (anchor[0] - vertical[2], anchor[1] - horizontal[2])
    best: tuple[float, str, Mapping[str, Any]] | None = None
    for obj in compiler_objects:
        if not isinstance(obj, Mapping):
            continue
        if str(obj.get("object_type") or "") not in GRID_ADOPT_COMPILER_TYPES:
            continue
        grid = obj.get("grid_location")
        if not isinstance(grid, Mapping):
            continue
        ref = str(grid.get("intersection_ref") or "")
        if ref.rsplit(":", 1)[-1].lower() != key:
            continue
        offset = grid.get("offset")
        scale = 1000.0 if str(grid.get("unit") or "m") == "m" else 1.0
        try:
            offset_x = float((offset or {}).get("x") or 0.0) * scale
            offset_y = float((offset or {}).get("y") or 0.0) * scale
        except (AttributeError, TypeError, ValueError):
            continue
        delta = (
            (click_offset[0] - offset_x) ** 2 + (click_offset[1] - offset_y) ** 2
        ) ** 0.5
        if delta > GRID_ADOPT_OFFSET_TOLERANCE:
            continue
        run_id = str(obj.get("object_id") or "").strip()
        if not run_id:
            continue
        if best is None or (delta, run_id) < (best[0], best[1]):
            best = (delta, run_id, obj)
    if best is None:
        return []

    run_id = best[1]
    id_set = {run_id}
    for item in best[2].get("segment_refs") or ():
        text = str(item or "").strip()
        if text:
            id_set.add(text)
    matched: list[Any] = []
    for obj in objects:
        if query.project_ref and not _scope_matches(obj, query.project_ref):
            continue
        if _object_building_ids(obj) & id_set:
            matched.append(obj)
    if not matched:
        return []

    def _adopt_order(obj: Any) -> tuple[int, int, str]:
        is_run = 0 if run_id in _object_building_ids(obj) else 1
        has_mark = 0 if str(_object_preview(obj).get("mark") or "").strip() else 1
        return (is_run, has_mark, _stable_key(obj))

    matched.sort(key=_adopt_order)
    hits: list[SelectionHit] = []
    seen: set[str] = set()
    for obj in matched:
        revision = _object_revision_ref(obj)
        if not revision or revision in seen:
            continue
        seen.add(revision)
        preview = _object_preview(obj)
        preview["adopted_via"] = NOTE_GRID_ADOPTED
        preview["grid_intersection"] = key
        hits.append(
            SelectionHit(
                object_revision_ref=revision,
                stable_key=_stable_key(obj),
                mapped_type=_mapped_type(obj),
                handle=query.handle,
                cad_entity=cad_entity_id(query.drawing_id, query.handle),
                source=SOURCE_LEDGER,
                preview=preview,
            )
        )
    return hits


def _column_marks(hits: Sequence[SelectionHit]) -> list[str]:
    marks: list[str] = []
    for hit in hits:
        if hit.mapped_type != "column":
            continue
        mark = str(hit.preview.get("mark") or "").strip()
        if mark and mark not in marks:
            marks.append(mark)
    return marks


def _schedule_rows_for_marks(
    facts: Sequence[Any],
    marks: Sequence[str],
    query: SelectionQuery,
) -> list[SelectionHit]:
    """schedule_row facts matching a column mark ride along as related hits.

    Cross-sheet by design (the schedule usually lives on another drawing),
    so no drawing filter applies. All rows for a mark are attached: a mark
    can have one row per elevation range.
    """

    wanted = {str(mark or "").strip().upper() for mark in marks}
    wanted.discard("")
    if not wanted:
        return []
    best_by_key: dict[str, tuple[int, Any]] = {}
    for fact in facts:
        if _fact_kind(fact) != "schedule_row":
            continue
        if query.project_ref and not _scope_matches(fact, query.project_ref):
            continue
        value = _fact_value(fact)
        if not isinstance(value, Mapping):
            continue
        if str(value.get("mark") or "").strip().upper() not in wanted:
            continue
        stable = _ground_stable_key(fact)
        if not stable:
            continue
        revision = _fact_revision(fact)
        previous = best_by_key.get(stable)
        if previous is not None and previous[0] >= revision:
            continue
        best_by_key[stable] = (revision, fact)
    hits: list[SelectionHit] = []
    for stable in sorted(best_by_key):
        _, fact = best_by_key[stable]
        value = _fact_value(fact)
        preview = _ground_preview(fact, "schedule_row")
        preview["linked_via"] = "member_mark"
        handles = _ground_fact_handles(value)
        drawings = sorted(_fact_drawings(fact))
        hits.append(
            SelectionHit(
                object_revision_ref="",
                stable_key=stable,
                mapped_type="schedule_row",
                handle=handles[0] if handles else "",
                cad_entity=cad_entity_id(
                    drawings[0] if drawings else "", handles[0] if handles else ""
                ),
                source=SOURCE_GROUND,
                preview=preview,
                miss_note=NOTE_GROUND_NOT_COMMITTED,
            )
        )
    return hits


def _append_related(
    result: SelectionResolveResult,
    extra: Sequence[SelectionHit],
) -> SelectionResolveResult:
    if not extra or result.status != "ok":
        return result
    existing = {hit.stable_key for hit in result.hits if hit.stable_key}
    fresh = [hit for hit in extra if hit.stable_key not in existing]
    if not fresh:
        return result
    room = max(result.limit - len(result.hits), 0)
    take = fresh[:room]
    hits = result.hits + tuple(
        _with_role(hit, "related", _hit_layer(hit)) for hit in take
    )
    return SelectionResolveResult(
        status="ok",
        hits=hits,
        truncated=result.truncated or len(fresh) > len(take),
        limit=result.limit,
        miss_reason=result.miss_reason,
        warning=result.warning,
    )


def _ground_fact_handles(value: Any) -> list[str]:
    """handles_from_value plus the singular ``cad_entity`` / ``evidence_refs``
    spellings used by annotation-family facts. Entities nested in block
    inserts are cited as ``cad-entity:DRW:path/to/HANDLE``; keep the leaf
    handle, which is what the renderer hit-index reports on a pick."""

    handles = list(handles_from_value(value))
    if not isinstance(value, Mapping):
        return handles
    seen = set(handles)
    extras: list[Any] = [value.get("cad_entity")]
    extras.extend(value.get("evidence_refs") or ())
    for item in extras:
        text = str(item or "")
        if ":" in text:
            text = text.rsplit(":", 1)[1]
        if "/" in text:
            text = text.rsplit("/", 1)[1]
        handle = normalize_handle(text)
        if handle and handle not in seen:
            seen.add(handle)
            handles.append(handle)
    return handles


def _handle_matches_non_axis_display(
    query: SelectionQuery,
    facts: Sequence[Any],
) -> bool:
    """True when the picked handle already answers as a non-axis Ground fact.

    A click on a pingfa mark / annotation / index bubble / schedule row
    must not also collect nearby axis_source lines as related hits.
    """

    if not query.handle:
        return False
    for fact in facts:
        kind = _fact_kind(fact)
        if kind not in GROUND_DISPLAY_FACT_KINDS or kind in _AXIS_DISPLAY_KINDS:
            continue
        if query.project_ref and not _scope_matches(fact, query.project_ref):
            continue
        drawings = _fact_drawings(fact)
        if query.drawing_id and drawings and query.drawing_id not in drawings:
            continue
        if query.handle in _ground_fact_handles(_fact_value(fact)):
            return True
    return False


def _query_handle_is_axis(
    query: SelectionQuery,
    facts: Sequence[Any],
) -> bool:
    """True when the picked handle is itself an axis_source / axis_member."""

    if not query.handle:
        return False
    for fact in facts:
        kind = _fact_kind(fact)
        if kind not in {"axis_source", "axis_member"}:
            continue
        if query.project_ref and not _scope_matches(fact, query.project_ref):
            continue
        drawings = _fact_drawings(fact)
        if query.drawing_id and drawings and query.drawing_id not in drawings:
            continue
        if query.handle in _ground_fact_handles(_fact_value(fact)):
            return True
    return False


def _axis_orientation_position(
    box: tuple[float, float, float, float],
    family: str = "",
) -> tuple[str, str, str, float]:
    """Return (orientation, direction, position_key, position) from a line bbox.

    Vertical axes (numeric family, zero width) sit on a constant X and
    extend along Y. Degenerate point bboxes fall back to family.
    """

    dx = abs(box[2] - box[0])
    dy = abs(box[3] - box[1])
    if dx < 1e-6 and dy < 1e-6:
        vertical = str(family or "").strip().lower() != "letter"
    else:
        vertical = dx <= dy
    if vertical:
        return "vertical", "Y", "x", (box[0] + box[2]) / 2.0
    return "horizontal", "X", "y", (box[1] + box[3]) / 2.0


def _axis_spacing_mm(
    value: Mapping[str, Any],
    facts: Sequence[Any],
) -> float | None:
    """Nearest same-drawing, same-family axis_source, in drawing millimetres."""

    box = bbox_from_value(value)
    drawing = str(value.get("drawing_id") or "").strip()
    family = str(value.get("family") or "").strip()
    if box is None or not drawing or not family:
        return None
    _, _, _, position = _axis_orientation_position(box, family)
    nearest: float | None = None
    for fact in facts:
        if _fact_kind(fact) != "axis_source":
            continue
        other = _fact_value(fact)
        if not isinstance(other, Mapping):
            continue
        if str(other.get("drawing_id") or "").strip() != drawing:
            continue
        if str(other.get("family") or "").strip() != family:
            continue
        other_box = bbox_from_value(other)
        if other_box is None:
            continue
        _, _, _, other_pos = _axis_orientation_position(other_box, family)
        gap = abs(other_pos - position)
        if gap < 1.0:
            continue
        if nearest is None or gap < nearest:
            nearest = gap
    return nearest


def _fill_axis_preview(
    preview: dict[str, Any],
    value: Mapping[str, Any],
    facts: Sequence[Any],
) -> None:
    """Derive orientation / position / spacing when Ground value omits them.

    Production axis_source facts store label/family/bbox/drawing_id/handle
    only. The model answers from preview, so empty orientation/spacing
    reads as "no parameters".
    """

    derived: list[str] = []
    box = bbox_from_value(value)
    if box is not None and "bbox" not in preview:
        preview["bbox"] = [box[0], box[1], box[2], box[3]]
        derived.append("bbox")
    family = str(value.get("family") or preview.get("family") or "")
    if box is not None:
        orientation, direction, position_key, position = _axis_orientation_position(
            box, family
        )
        if "orientation" not in preview:
            preview["orientation"] = orientation
            derived.append("orientation")
        if "direction" not in preview:
            preview["direction"] = direction
            derived.append("direction")
        if "position_key" not in preview:
            preview["position_key"] = position_key
            derived.append("position_key")
        if "position" not in preview:
            preview["position"] = position
            derived.append("position")
    spacing = preview.get("spacing")
    if spacing is None or spacing == "":
        computed = _axis_spacing_mm(value, facts)
        if computed is not None:
            preview["spacing"] = round(computed, 3)
            derived.append("spacing")
    if "unit" not in preview:
        preview["unit"] = "mm"
        derived.append("unit")
    if derived:
        preview["derived"] = True
        preview["derived_fields"] = derived


def _ground_preview(
    fact: Any, kind: str, facts: Sequence[Any] = ()
) -> dict[str, Any]:
    value = _fact_value(fact)
    preview: dict[str, Any] = {
        "object_type": GROUND_DISPLAY_TYPE_BY_KIND.get(kind, kind),
        "fact_kind": kind,
    }
    fact_ref = _fact_ref(fact)
    if fact_ref:
        preview["fact_ref"] = fact_ref
    if isinstance(value, Mapping):
        for key in GROUND_PREVIEW_VALUE_KEYS.get(kind, ()):
            item = value.get(key)
            if item is not None and item != "":
                preview[key] = item
        if kind in {"axis_source", "axis_member", "axis_grid"}:
            _fill_axis_preview(preview, value, facts)
    unit = getattr(fact, "unit", None)
    if unit and "unit" not in preview:
        preview["unit"] = unit
    return preview


def _ground_stable_key(fact: Any) -> str:
    if isinstance(fact, Mapping):
        return str(fact.get("stable_key") or fact.get("record_id") or "").strip()
    return str(
        getattr(fact, "stable_key", None) or getattr(fact, "record_id", None) or ""
    ).strip()


def _fact_revision(fact: Any) -> int:
    raw = fact.get("revision") if isinstance(fact, Mapping) else getattr(fact, "revision", None)
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 0


def _point_to_axis_distances(
    point: tuple[float, float],
    box: tuple[float, float, float, float],
) -> tuple[float, float]:
    """Along-segment and perpendicular distances to an axis-line bbox.

    Vertical axes (zero width) sit on a constant X; horizontal axes on Y.
    Collinear extension past the segment ends raises the along component
    only, so a click 936 mm *beside* the line is not treated like a click
    936 mm past the bubble.
    """

    x, y = point
    xmin, ymin, xmax, ymax = box
    width = abs(xmax - xmin)
    height = abs(ymax - ymin)
    along_x = max(xmin - x, 0.0, x - xmax)
    along_y = max(ymin - y, 0.0, y - ymax)
    if width <= height:
        return along_y, abs(x - (xmin + xmax) / 2.0)
    return along_x, abs(y - (ymin + ymax) / 2.0)


def _query_anchor_point(query: SelectionQuery) -> tuple[float, float] | None:
    """Where the user actually clicked, for distance tie-breaks.

    A desktop pick sends the entity bbox rather than a point, so falling back
    to the bbox centre keeps the sheet under the cursor from tying with every
    other sheet that shares the CAD handle.
    """

    if query.point is not None:
        return query.point
    if query.bbox is None:
        return None
    xmin, ymin, xmax, ymax = query.bbox
    return ((xmin + xmax) / 2.0, (ymin + ymax) / 2.0)


def _point_to_box_distance(
    point: tuple[float, float],
    box: tuple[float, float, float, float],
) -> float:
    dx = max(box[0] - point[0], 0.0, point[0] - box[2])
    dy = max(box[1] - point[1], 0.0, point[1] - box[3])
    return (dx * dx + dy * dy) ** 0.5


def _tolerant_box(
    box: tuple[float, float, float, float],
) -> tuple[float, float, float, float]:
    """Give a line-shaped box enough width to be intersected reliably.

    A side thinner than the tolerance cannot be compared exactly against a
    rounded copy of itself, so widen it symmetrically before testing overlap.
    """

    xmin, ymin, xmax, ymax = box
    pad = GROUND_DEGENERATE_BOX_TOLERANCE
    if xmax - xmin < pad:
        xmin, xmax = xmin - pad, xmax + pad
    if ymax - ymin < pad:
        ymin, ymax = ymin - pad, ymax + pad
    return (xmin, ymin, xmax, ymax)


def _box_fit_distance(
    query_box: tuple[float, float, float, float],
    box: tuple[float, float, float, float],
) -> float:
    """How far a candidate is from *being* the box the user picked.

    Intersection alone cannot rank: a horizontal axis spanning the sheet
    crosses a picked vertical line and scores exactly what the picked line
    scores against itself. Centre offset plus extent mismatch separates them —
    a box that coincides with the pick scores near zero, one that merely
    crosses it pays its own length.
    """

    qxmin, qymin, qxmax, qymax = query_box
    xmin, ymin, xmax, ymax = box
    dx = (qxmin + qxmax) / 2.0 - (xmin + xmax) / 2.0
    dy = (qymin + qymax) / 2.0 - (ymin + ymax) / 2.0
    centre_gap = (dx * dx + dy * dy) ** 0.5
    extent_gap = (
        abs((qxmax - qxmin) - (xmax - xmin))
        + abs((qymax - qymin) - (ymax - ymin))
    )
    return centre_gap + extent_gap


def _compiler_not_committed_note(
    query: SelectionQuery,
    compiler_objects: Sequence[Mapping[str, Any]],
) -> str:
    for obj in compiler_objects:
        compiler_type = str(obj.get("object_type") or obj.get("compiler_object_type") or "")
        mapped = str(obj.get("mapped_type") or _guess_mapped(compiler_type))
        handles = handles_from_value(obj.get("evidence_refs") or obj.get("handles") or obj)
        box = bbox_from_value(obj)
        compiler_id = str(obj.get("object_id") or obj.get("compiler_object_id") or "").strip()
        if query.building_object_ids:
            if compiler_id not in query.building_object_ids:
                continue
        elif query.handle:
            if query.handle not in handles:
                continue
        elif query.bbox is not None:
            if box is None or not boxes_intersect(query.bbox, box):
                continue
        else:
            continue
        if _is_not_committed(compiler_type, mapped):
            return (
                f"{compiler_type or mapped or 'object'} recognized in compiler "
                "outputs but not committed this wave"
            )
    return ""


def _active_pick_anchor(
    active: Mapping[str, Any],
) -> tuple[float, float] | None:
    """Where the cursor was when the entity in the snapshot was picked.

    The desktop sends the click position alongside the entity. Snapshots that
    predate that field leave only the bbox, whose centre is the midpoint of an
    axis line: on a sheet whose grid lines cross a dozen others, that names the
    intersection the user meant for one click in ten and the wrong one for the
    rest. The fallback stays for old snapshots, but the click wins whenever the
    client sent it.
    """

    click = _as_point(active.get("point"))
    if click is not None:
        return click
    box = _as_bbox(active.get("bbox"))
    if box is None:
        return None
    return ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)


def _as_point(value: Any) -> tuple[float, float] | None:
    if isinstance(value, Mapping):
        try:
            return (float(value["x"]), float(value["y"]))
        except (KeyError, TypeError, ValueError):
            return None
    if isinstance(value, (list, tuple)) and len(value) == 2:
        try:
            return (float(value[0]), float(value[1]))
        except (TypeError, ValueError):
            return None
    return None


def _finish(
    hits: list[SelectionHit],
    limit: int,
    *,
    warning: str = "",
    point: tuple[float, float] | None = None,
    region: tuple[float, float, float, float] | None = None,
) -> SelectionResolveResult:
    hits = _converge_hits(hits, point=point, region=region)
    truncated = len(hits) > limit
    clipped = tuple(hits[:limit])
    return SelectionResolveResult(
        status="ok" if clipped else "empty",
        hits=clipped,
        truncated=truncated,
        limit=limit,
        warning=warning,
    )


def _as_bbox(value: Any) -> tuple[float, float, float, float] | None:
    if isinstance(value, Mapping):
        try:
            xmin = float(value["xmin"])
            ymin = float(value["ymin"])
            xmax = float(value["xmax"])
            ymax = float(value["ymax"])
        except (KeyError, TypeError, ValueError):
            try:
                xmin = float(value["x"])
                ymin = float(value["y"])
                width = float(value["w"] if "w" in value else value["width"])
                height = float(value["h"] if "h" in value else value["height"])
            except (KeyError, TypeError, ValueError):
                return None
            xmax = xmin + width
            ymax = ymin + height
        if xmax < xmin or ymax < ymin:
            return None
        return (xmin, ymin, xmax, ymax)
    if isinstance(value, (list, tuple)) and len(value) == 4:
        try:
            xmin, ymin, xmax, ymax = (float(item) for item in value)
        except (TypeError, ValueError):
            return None
        if xmax < xmin or ymax < ymin:
            return None
        return (xmin, ymin, xmax, ymax)
    return None


def _fact_value(fact: Any) -> Any:
    if isinstance(fact, GroundFact):
        return fact.value
    if isinstance(fact, Mapping):
        return fact.get("value", fact)
    return getattr(fact, "value", None)


def _fact_ref(fact: Any) -> str:
    if isinstance(fact, Mapping):
        return str(fact.get("record_id") or fact.get("fact_ref") or "").strip()
    record_id = getattr(fact, "record_id", None)
    if record_id:
        return str(record_id)
    to_record = getattr(fact, "to_record", None)
    if callable(to_record):
        try:
            return str((to_record() or {}).get("record_id") or "").strip()
        except Exception:
            return ""
    return ""


def _object_revision_ref(obj: Any) -> str:
    if isinstance(obj, Mapping):
        return str(obj.get("object_revision_ref") or obj.get("record_id") or "").strip()
    return str(
        getattr(obj, "object_revision_ref", None)
        or getattr(obj, "record_id", None)
        or ""
    ).strip()


def _stable_key(obj: Any) -> str:
    if isinstance(obj, Mapping):
        return str(obj.get("stable_key") or "").strip()
    return str(getattr(obj, "stable_key", "") or "").strip()


def _mapped_type(obj: Any) -> str:
    if isinstance(obj, Mapping):
        return str(obj.get("object_type") or obj.get("mapped_type") or "").strip()
    return str(
        getattr(obj, "object_type", None)
        or getattr(obj, "canonical_object_type", None)
        or ""
    ).strip()


def _rank_handle_facts(
    facts: Sequence[Any],
    handle: str,
    drawing_id: str,
) -> list[Any]:
    ranked: list[tuple[int, int, Any]] = []
    for fact in facts:
        handles = handles_from_value(_fact_value(fact))
        if handle not in handles:
            continue
        drawings = _fact_drawings(fact)
        if drawing_id and drawings and drawing_id not in drawings:
            continue
        composite = 0 if drawing_id and drawing_id in drawings else 1
        preferred_kind = 0 if _fact_kind(fact) in GEOMETRY_FACT_KINDS else 1
        ranked.append((composite, preferred_kind, fact))
    ranked.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in ranked]


def _rank_bbox_facts(
    facts: Sequence[Any],
    bbox: tuple[float, float, float, float],
    drawing_id: str,
) -> list[Any]:
    ranked: list[tuple[int, int, Any]] = []
    for fact in facts:
        box = bbox_from_value(_fact_value(fact))
        if box is None or not boxes_intersect(bbox, box):
            continue
        drawings = _fact_drawings(fact)
        if drawing_id and drawings and drawing_id not in drawings:
            continue
        composite = 0 if drawing_id and drawing_id in drawings else 1
        preferred_kind = 0 if _fact_kind(fact) in GEOMETRY_FACT_KINDS else 1
        ranked.append((composite, preferred_kind, fact))
    ranked.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in ranked]


def _fact_drawings(fact: Any) -> set[str]:
    drawings: set[str] = set()
    value = _fact_value(fact)
    if isinstance(value, Mapping):
        for key in ("drawing_id", "source_sheet_ref"):
            raw = str(value.get(key) or "").strip()
            if raw.startswith("drawing:"):
                raw = raw.split(":", 1)[1]
            if raw:
                drawings.add(raw)
        # index_link facts are scoped to the sheet the reconciler ran on,
        # while the bubble entity lives on another drawing: trust the
        # cad_entity spelling (singular or plural) for the pick drawing.
        entity_items = list(value.get("cad_entities") or ())
        entity_items.append(value.get("cad_entity"))
        for item in entity_items:
            text = str(item or "")
            if text.lower().startswith("cad-entity:"):
                parts = text.split(":")
                if len(parts) >= 3 and parts[1]:
                    drawings.add(parts[1])
    scope = getattr(fact, "scope", None)
    if scope is not None:
        raw = str(getattr(scope, "drawing_ref", "") or "").strip()
        if raw.startswith("drawing:"):
            raw = raw.split(":", 1)[1]
        if raw:
            drawings.add(raw)
    if isinstance(fact, Mapping):
        raw = str(fact.get("drawing_id") or "").strip()
        if raw:
            drawings.add(raw)
    return drawings


def _fact_pick_drawings(fact: Any) -> set[str]:
    """Drawings the *entity* lives on, excluding extraction provenance.

    ``_fact_drawings`` unions the entity spelling with ``scope.drawing_ref``,
    which names the sheet an extractor happened to run on. Axis facts are
    re-emitted once per processed sheet, so that union makes every sheet's
    copy of a shared CAD handle look like it belongs to whichever sheet the
    caller asked for. Picking must go by the entity spelling alone; callers
    fall back to ``_fact_drawings`` when a fact does not name its own drawing.
    """

    drawings: set[str] = set()
    value = _fact_value(fact)
    if isinstance(value, Mapping):
        for key in ("drawing_id", "source_sheet_ref"):
            raw = str(value.get(key) or "").strip()
            if raw.startswith("drawing:"):
                raw = raw.split(":", 1)[1]
            if raw:
                drawings.add(raw)
        entity_items = list(value.get("cad_entities") or ())
        entity_items.append(value.get("cad_entity"))
        for item in entity_items:
            text = str(item or "")
            if text.lower().startswith("cad-entity:"):
                parts = text.split(":")
                if len(parts) >= 3 and parts[1]:
                    drawings.add(parts[1])
    if isinstance(fact, Mapping):
        raw = str(fact.get("drawing_id") or "").strip()
        if raw:
            drawings.add(raw)
    return drawings


def _fact_kind(fact: Any) -> str:
    if isinstance(fact, Mapping):
        return str(fact.get("fact_kind") or "").strip()
    return str(getattr(fact, "fact_kind", "") or "").strip()


def _expand_geometry_refs(
    refs: Iterable[str],
    binding_by_ref: Mapping[str, Any],
) -> list[str]:
    expanded: list[str] = []
    seen: set[str] = set()
    for ref in refs:
        binding = binding_by_ref.get(ref)
        fact_refs = _geometry_fact_refs(binding) if binding is not None else (ref,)
        for fact_ref in fact_refs:
            if fact_ref and fact_ref not in seen:
                seen.add(fact_ref)
                expanded.append(fact_ref)
    return expanded


def _geometry_fact_refs(binding: Any) -> tuple[str, ...]:
    if isinstance(binding, Mapping):
        refs = binding.get("geometry_fact_refs") or ()
        return tuple(str(item) for item in refs if str(item).strip())
    refs = getattr(binding, "geometry_fact_refs", ()) or ()
    return tuple(str(item) for item in refs if str(item).strip())


def _geometry_refs(obj: Any) -> Iterable[str]:
    if isinstance(obj, Mapping):
        refs = obj.get("geometry_binding_refs") or obj.get("geometry_fact_refs") or ()
        return [str(item) for item in refs if str(item).strip()]
    refs = getattr(obj, "geometry_binding_refs", None) or getattr(obj, "geometry_fact_refs", ())
    return [str(item) for item in refs or () if str(item).strip()]


def _scope_matches(item: Any, project_ref: str) -> bool:
    if not project_ref:
        return True
    scope = getattr(item, "scope", None)
    if scope is not None:
        raw = str(getattr(scope, "project_ref", "") or "")
        return (not raw) or raw == project_ref
    if isinstance(item, Mapping):
        raw = str(item.get("project_ref") or "")
        nested = item.get("scope")
        if isinstance(nested, Mapping):
            raw = raw or str(nested.get("project_ref") or "")
        return (not raw) or raw == project_ref
    return True


def _object_property_map(obj: Any) -> dict[str, Any]:
    properties: dict[str, Any] = {}
    rows = getattr(obj, "properties", None)
    if rows is None and isinstance(obj, Mapping):
        rows = obj.get("properties") or ()
    for item in rows or ():
        if isinstance(item, Mapping):
            name = str(item.get("property_name") or item.get("name") or "").strip()
            if name:
                properties[name] = item.get("value")
            continue
        name = str(getattr(item, "property_name", "") or "").strip()
        if name:
            properties[name] = getattr(item, "value", None)
    return properties


def _object_building_ids(obj: Any) -> set[str]:
    ids: set[str] = set()
    properties = _object_property_map(obj)
    for key in ("compiler_object_id", "building_object_id"):
        text = str(properties.get(key) or "").strip()
        if text:
            ids.add(text)
    if isinstance(obj, Mapping):
        for key in ("compiler_object_id", "building_object_id", "object_id"):
            text = str(obj.get(key) or "").strip()
            if text:
                ids.add(text)
    else:
        for key in ("compiler_object_id", "building_object_id", "object_id"):
            text = str(getattr(obj, key, "") or "").strip()
            if text:
                ids.add(text)
    stable = _stable_key(obj)
    if stable:
        ids.add(stable)
        parts = stable.split(":", 2)
        if len(parts) == 3 and parts[2]:
            ids.add(parts[2])
    return {item for item in ids if item}


LAYER_RANK = {
    "instance": 0,
    "segment": 1,
    "run": 2,
    "other": 3,
    "type": 4,
}
# Door/Window share an opening-family handle with OpeningInstance (CH-2).
# Prefer the leaf over the host Opening when the click hits the same hole.
TYPE_RANK = {
    "Door": 0,
    "Window": 0,
    "Opening": 1,
}


def _hit_layer(hit: SelectionHit) -> str:
    token = f"{hit.stable_key} {hit.preview.get('compiler_object_id') or ''}".lower()
    if "design-segment" in token:
        return "segment"
    if "-type:" in token or token.startswith("canonical:") and ":type:" in token:
        return "type"
    if any(part in token for part in (":beam-type:", ":column-type:", ":wall-type:", "-type:")):
        return "type"
    if any(part in token for part in (":column-run:", ":wall-run:", "-run:")):
        return "run"
    if "instance" in token or hit.mapped_type in {"Door", "Window", "Opening"}:
        return "instance"
    return "other"


def _with_role(hit: SelectionHit, role: str, layer: str) -> SelectionHit:
    return SelectionHit(
        object_revision_ref=hit.object_revision_ref,
        stable_key=hit.stable_key,
        mapped_type=hit.mapped_type,
        handle=hit.handle,
        cad_entity=hit.cad_entity,
        source=hit.source,
        bbox=hit.bbox,
        preview=dict(hit.preview),
        miss_note=hit.miss_note,
        role=role,
        layer=layer,
    )


def _point_in_box(
    point: tuple[float, float],
    box: tuple[float, float, float, float],
) -> bool:
    return box[0] <= point[0] <= box[2] and box[1] <= point[1] <= box[3]


def _distance_to_box_center(
    point: tuple[float, float],
    box: tuple[float, float, float, float],
) -> float:
    cx = (box[0] + box[2]) / 2.0
    cy = (box[1] + box[3]) / 2.0
    return (cx - point[0]) ** 2 + (cy - point[1]) ** 2


def _box_area(box: tuple[float, float, float, float]) -> float:
    return max(0.0, box[2] - box[0]) * max(0.0, box[3] - box[1])


def _intersection_box(
    first: tuple[float, float, float, float],
    second: tuple[float, float, float, float],
) -> tuple[float, float, float, float] | None:
    xmin = max(first[0], second[0])
    ymin = max(first[1], second[1])
    xmax = min(first[2], second[2])
    ymax = min(first[3], second[3])
    if xmax < xmin or ymax < ymin:
        return None
    return (xmin, ymin, xmax, ymax)


def _box_contained(
    inner: tuple[float, float, float, float],
    outer: tuple[float, float, float, float],
) -> bool:
    return (
        inner[0] >= outer[0]
        and inner[1] >= outer[1]
        and inner[2] <= outer[2]
        and inner[3] <= outer[3]
    )


def _coverage_in_region(
    box: tuple[float, float, float, float],
    region: tuple[float, float, float, float],
) -> float:
    area = _box_area(box)
    if area <= 0:
        return 0.0
    overlap = _intersection_box(box, region)
    if overlap is None:
        return 0.0
    return _box_area(overlap) / area


def _type_rank(mapped_type: str) -> int:
    return TYPE_RANK.get(mapped_type, 2)


def _converge_rank(
    hit: SelectionHit,
    layer: str,
    point: tuple[float, float] | None,
    region: tuple[float, float, float, float] | None = None,
) -> tuple[int, float, int, int, str]:
    box = _as_bbox(hit.bbox)
    layer_rank = LAYER_RANK.get(layer, 9)
    type_rank = _type_rank(hit.mapped_type)
    if region is not None:
        if box is None:
            return (1, 0.0, type_rank, layer_rank, hit.stable_key)
        contained = 0 if _box_contained(box, region) else 1
        return (
            contained,
            -_coverage_in_region(box, region),
            type_rank,
            layer_rank,
            hit.stable_key,
        )
    if point is None or box is None:
        return (1, float("inf"), type_rank, layer_rank, hit.stable_key)
    inside = 0 if _point_in_box(point, box) else 1
    return (
        inside,
        _distance_to_box_center(point, box),
        type_rank,
        layer_rank,
        hit.stable_key,
    )


def _converge_hits(
    hits: list[SelectionHit],
    point: tuple[float, float] | None = None,
    region: tuple[float, float, float, float] | None = None,
) -> list[SelectionHit]:
    if not hits:
        return hits
    layered = [(_hit_layer(item), item) for item in hits]
    has_concrete = any(layer in {"instance", "segment", "run"} for layer, _ in layered)
    if has_concrete:
        layered = [
            (layer, hit) for layer, hit in layered
            if layer != "type"
        ] or layered
    ranked = sorted(
        layered,
        key=lambda pair: _converge_rank(pair[1], pair[0], point, region),
    )
    return [
        _with_role(hit, "primary" if index == 0 else "related", layer)
        for index, (layer, hit) in enumerate(ranked)
    ]


def _object_matches_building_ids(obj: Any, ids: Sequence[str]) -> bool:
    have = _object_building_ids(obj)
    return any(item in have for item in ids if item)


def _object_preview(obj: Any) -> dict[str, Any]:
    properties = _object_property_map(obj)
    preview = {"object_type": _mapped_type(obj)}
    for key in ("compiler_object_id", "mark", "width_mm", "depth_mm", "member_mark"):
        if key in properties:
            preview[key] = properties[key]
    return preview


def _compiler_preview(obj: Mapping[str, Any], compiler_type: str, mapped: str) -> dict[str, Any]:
    marks = []
    for item in obj.get("member_marks") or ():
        if isinstance(item, Mapping):
            text = str(item.get("text") or "").strip()
        else:
            text = str(item or "").strip()
        if text:
            marks.append(text)
    return {
        "object_type": mapped,
        "compiler_object_type": compiler_type,
        "compiler_object_id": str(obj.get("object_id") or ""),
        "marks": marks,
        "source": SOURCE_COMPILER,
    }


def _guess_mapped(compiler_type: str) -> str:
    text = str(compiler_type or "")
    if text.startswith("Column"):
        return "column"
    if text.startswith("Beam"):
        return "beam"
    if text.startswith("Wall"):
        return "wall"
    if text.startswith("Slab"):
        return "slab"
    if text.startswith("Door"):
        return "Door"
    if text.startswith("Window"):
        return "Window"
    if text.startswith("Opening"):
        return "Opening"
    if text == "Space":
        return "Space"
    return text


def _is_not_committed(compiler_type: str, mapped: str) -> bool:
    if mapped in NOT_COMMITTED_MAPPED:
        return True
    return compiler_type.startswith(NOT_COMMITTED_COMPILER_PREFIXES)


__all__ = [
    "DEFAULT_LIMIT",
    "MAX_LIMIT",
    "MISS_CROSS_PROJECT",
    "MISS_EMPTY_REGION",
    "HINT_POINT_REQUIRES_ANCHOR",
    "GRID_ADOPT_OFFSET_TOLERANCE",
    "GRID_ADOPT_TOLERANCE",
    "GROUND_DISPLAY_FACT_KINDS",
    "GROUND_POINT_ADOPT_FACT_KINDS",
    "GROUND_POINT_TOLERANCE",
    "GROUND_AXIS_PERP_TOLERANCE",
    "GROUND_DEGENERATE_BOX_TOLERANCE",
    "NOTE_GRID_ADOPTED",
    "NOTE_POINT_ADOPTED",
    "HINT_GROUND_HITS",
    "HINT_HANDLE_ADOPTED_BY_POINT",
    "HINT_HANDLE_NOT_FOUND",
    "HINT_HANDLE_SPANS_DRAWINGS",
    "MISS_NO_SELECTION",
    "MISS_NOT_FOUND",
    "MISS_TYPE_NOT_COMMITTED",
    "NOTE_GROUND_NOT_COMMITTED",
    "SOURCE_COMPILER",
    "SOURCE_GROUND",
    "SOURCE_LEDGER",
    "SelectionHit",
    "SelectionQuery",
    "SelectionResolveResult",
    "bbox_from_value",
    "boxes_intersect",
    "cad_entity_id",
    "clamp_limit",
    "handles_from_value",
    "clear_resolve_source_cache",
    "collect_resolve_sources",
    "commits_fingerprint",
    "load_compiler_objects",
    "load_resolve_sources",
    "warmup_resolve_sources",
    "normalize_building_object_ids",
    "normalize_handle",
    "query_from_snapshot",
    "resolve_selection",
    "resolve_sources_fingerprint",
]
