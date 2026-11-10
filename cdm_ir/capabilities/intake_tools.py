"""Compiler-output intake extractors. Write Ground only; never call title-block LLM."""

from __future__ import annotations

import json
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from cdm_ir.capabilities.cad_entity import cad_entity_key
from cdm_ir.capabilities.paging import REGION_DEFAULT_LIMIT, REGION_MAX_LIMIT, limit_warnings
from cdm_ir.kernel.contracts import canonical_hash, stable_id
from cdm_ir.vnext.desktop_bridge.catalog import (
    SHEET_PACKAGE_PREFIX,
    default_view,
    iter_jsonl,
    list_geometry_files,
    load_sheet_header,
    load_sheet_titles,
    load_workspace,
    preview_png,
    read_json,
    read_json_prefix,
    region_id_from_geometry,
    sheet_package_paths,
)


LLM_TITLE_TASK = "title_block_text_organization"
FIELD_SOURCES = frozenset({"ladder_recovered", "sheet_package", "sheet_context"})
CENSUS_MAX_SHEETS = 80


@runtime_checkable
class IntakeCatalogPort(Protocol):
    def list_sheets(self) -> Mapping[str, Any]:
        """Compiled sheet catalog rows. Never invent geometry."""

    def list_regions(self, drawing_id: str) -> Mapping[str, Any]:
        """Working-set region rows for one drawing."""

    def sheet_header(self, drawing_id: str) -> Mapping[str, Any]:
        """Sheet-package header (no entity array)."""

    def region_header(self, drawing_id: str, region_id: str) -> Mapping[str, Any]:
        """Geometry-file header including world_xyxy / frame_bbox."""

    def title_ladder_rows(self) -> Sequence[Mapping[str, Any]]:
        """Deterministic recovered title-block fields, if the compiler wrote them."""

    def workspace_meta(self) -> Mapping[str, Any]:
        """Project-level workspace.json fields."""

    def detected_region_rows(self) -> Sequence[Mapping[str, Any]]:
        """Optional documents/regions.jsonl rows (region_type + bbox)."""

    def structure_specialist_projection(self) -> Mapping[str, Any]:
        """P0-P2 structure candidates/coverage from registered component projections."""


class NullIntakeCatalogPort:
    """Fail-closed port: empty catalogs, no throw."""

    available = False

    def list_sheets(self) -> Mapping[str, Any]:
        return {"project_id": "", "sheets": []}

    def list_regions(self, drawing_id: str) -> Mapping[str, Any]:
        return {"project_id": "", "drawing_id": drawing_id, "regions": []}

    def sheet_header(self, drawing_id: str) -> Mapping[str, Any]:
        del drawing_id
        return {}

    def region_header(self, drawing_id: str, region_id: str) -> Mapping[str, Any]:
        del drawing_id, region_id
        return {}

    def title_ladder_rows(self) -> Sequence[Mapping[str, Any]]:
        return ()

    def workspace_meta(self) -> Mapping[str, Any]:
        return {}

    def detected_region_rows(self) -> Sequence[Mapping[str, Any]]:
        return ()

    def storey_height_payloads(self) -> Sequence[Mapping[str, Any]]:
        return ()

    def table_rows(self) -> Sequence[Mapping[str, Any]]:
        return ()

    def column_page_rows(self) -> Sequence[Mapping[str, Any]]:
        return ()

    def index_bubble_rows(self) -> Sequence[Mapping[str, Any]]:
        return ()

    def sheet_number_rows(self) -> Sequence[Mapping[str, Any]]:
        return ()

    def elevation_marks(self) -> Sequence[Mapping[str, Any]]:
        return ()

    def door_window_schedule_rows(self) -> Sequence[Mapping[str, Any]]:
        return ()

    def grid_axis_rows(self) -> Sequence[Mapping[str, Any]]:
        return ()

    def structure_specialist_projection(self) -> Mapping[str, Any]:
        return {"candidates": [], "coverages": [], "revision_hash": ""}


class CompilerIntakeCatalogPort:
    """Read-only adapter over one compiler outputs root."""

    def __init__(self, compiler_root: str | Path) -> None:
        self.root = Path(compiler_root).expanduser().resolve()

    @property
    def available(self) -> bool:
        if not self.root.is_dir():
            return False
        return (self.root / "workspace.json").is_file() or (self.root / "sheet-packages").is_dir()

    def list_sheets(self) -> Mapping[str, Any]:
        return {"project_id": self.root.name, "sheets": _sheet_rows(self.root)}

    def list_regions(self, drawing_id: str) -> Mapping[str, Any]:
        drawing = str(drawing_id or "").strip()
        if not drawing or not self.root.is_dir():
            return {"project_id": self.root.name, "drawing_id": drawing, "regions": []}
        snap = _catalog_snapshot(self.root)
        cached = snap.regions.get(drawing)
        if cached is None:
            cached = _load_working_regions(self.root, drawing)
            snap.regions[drawing] = cached
        return {
            "project_id": self.root.name,
            "drawing_id": drawing,
            "regions": [dict(item) for item in cached],
        }

    def sheet_header(self, drawing_id: str) -> Mapping[str, Any]:
        drawing = str(drawing_id or "").strip()
        if not drawing:
            return {}
        header = _catalog_snapshot(self.root).headers.get(drawing)
        return dict(header) if header else {}

    def region_header(self, drawing_id: str, region_id: str) -> Mapping[str, Any]:
        drawing = str(drawing_id or "").strip()
        region = str(region_id or "").strip()
        if not drawing or not region:
            return {}
        snap = _catalog_snapshot(self.root)
        key = (drawing, region)
        cached = snap.region_headers.get(key)
        if cached is None:
            folder = self.root / "components" / "sheet_regions"
            path = folder / f"{drawing}-{region}-geometry.json"
            cached = read_json_prefix(path, "entities") if path.is_file() else {}
            snap.region_headers[key] = cached
        return dict(cached)

    def title_ladder_rows(self) -> Sequence[Mapping[str, Any]]:
        return _catalog_snapshot(self.root).ladder

    def workspace_meta(self) -> Mapping[str, Any]:
        return dict(_catalog_snapshot(self.root).workspace)

    def detected_region_rows(self) -> Sequence[Mapping[str, Any]]:
        return _catalog_snapshot(self.root).detected

    def catalog_revision_hash(self) -> str:
        return _catalog_snapshot(self.root).catalog_hash

    def axis_family_rows(self) -> Sequence[Mapping[str, Any]]:
        snap = _catalog_snapshot(self.root)
        if snap.axis_observations is None:
            snap.axis_observations = tuple(
                iter_jsonl(self.root / "components" / "axis_extractor" / "observations.jsonl")
            )
        return snap.axis_observations

    def axis_assembly(self) -> Mapping[str, Any]:
        snap = _catalog_snapshot(self.root)
        if snap.axis_assembly is None:
            path = self.root / "components" / "axis_extractor" / "assembly.json"
            loaded = read_json(path) if path.is_file() else {}
            snap.axis_assembly = dict(loaded) if isinstance(loaded, Mapping) else {}
        return dict(snap.axis_assembly)

    def grid_axis_rows(self) -> Sequence[Mapping[str, Any]]:
        snap = _catalog_snapshot(self.root)
        if snap.grid_axes is None:
            snap.grid_axes = tuple(
                item
                for item in iter_jsonl(
                    self.root / "spatial-observations" / "grids.jsonl"
                )
                if str(item.get("object_type") or "") == "GridAxis"
            )
        return snap.grid_axes

    def annotation_rows(self) -> Sequence[Mapping[str, Any]]:
        snap = _catalog_snapshot(self.root)
        if snap.annotation_observations is None:
            snap.annotation_observations = tuple(
                iter_jsonl(
                    self.root / "components" / "annotation_extractor" / "observations.jsonl"
                )
            )
        return snap.annotation_observations

    def rebar_notation_rows(self) -> Sequence[Mapping[str, Any]]:
        snap = _catalog_snapshot(self.root)
        if snap.rebar_notation is None:
            path = self.root / "knowledge" / "rebar-notation" / "rebar_notation.json"
            loaded = read_json(path) if path.is_file() else {}
            results = loaded.get("results") if isinstance(loaded, Mapping) else []
            snap.rebar_notation = tuple(
                item for item in (results or ()) if isinstance(item, Mapping)
            )
        return snap.rebar_notation

    def storey_height_payloads(self) -> Sequence[Mapping[str, Any]]:
        snap = _catalog_snapshot(self.root)
        if snap.storey_payloads is None:
            snap.storey_payloads = tuple(_load_storey_payloads(self.root))
        return snap.storey_payloads

    def table_rows(self) -> Sequence[Mapping[str, Any]]:
        snap = _catalog_snapshot(self.root)
        if snap.table_observations is None:
            snap.table_observations = tuple(
                iter_jsonl(self.root / "components" / "table_extractor" / "observations.jsonl")
            )
        return snap.table_observations

    def column_page_rows(self) -> Sequence[Mapping[str, Any]]:
        snap = _catalog_snapshot(self.root)
        if snap.column_observations is None:
            snap.column_observations = tuple(
                iter_jsonl(self.root / "components" / "column_extractor" / "observations.jsonl")
            )
        return snap.column_observations

    def index_bubble_rows(self) -> Sequence[Mapping[str, Any]]:
        snap = _catalog_snapshot(self.root)
        if snap.index_bubbles is None:
            snap.index_bubbles = tuple(_load_index_bubbles(self.root))
        return snap.index_bubbles

    def sheet_number_rows(self) -> Sequence[Mapping[str, Any]]:
        snap = _catalog_snapshot(self.root)
        if snap.sheet_numbers is None:
            snap.sheet_numbers = tuple(_load_sheet_numbers(self.root))
        return snap.sheet_numbers

    def elevation_marks(self) -> Sequence[Mapping[str, Any]]:
        snap = _catalog_snapshot(self.root)
        if snap.elevation_marks is None:
            vertical = read_json(
                self.root / "components" / "vertical_system" / "observations.json"
            ) if (self.root / "components" / "vertical_system" / "observations.json").is_file() else {}
            marks = vertical.get("elevation_marks") if isinstance(vertical, Mapping) else []
            snap.elevation_marks = tuple(
                item for item in (marks or ()) if isinstance(item, Mapping)
            )
        return snap.elevation_marks

    def door_window_schedule_rows(self) -> Sequence[Mapping[str, Any]]:
        snap = _catalog_snapshot(self.root)
        if snap.door_window_schedule is None:
            snap.door_window_schedule = tuple(
                iter_jsonl(
                    self.root / "components" / "door_window_schedule_extractor" / "observations.jsonl"
                )
            )
        return snap.door_window_schedule

    def structure_specialist_projection(self) -> Mapping[str, Any]:
        """Load specialist artifacts without promoting unresolved receipts."""

        from cdm_ir.disciplines.structure.extractors.contracts import (
            CANDIDATE_SCHEMA_VERSION,
        )
        from cdm_ir.extractors.manifests import STRUCTURE_SPECIALIST_EXTRACTOR_IDS

        candidates: list[dict[str, Any]] = []
        coverages: list[dict[str, Any]] = []
        revisions: list[dict[str, Any]] = []
        for extractor_id in STRUCTURE_SPECIALIST_EXTRACTOR_IDS:
            folder = self.root / "components" / extractor_id
            observations = folder / "observations.jsonl"
            coverage_path = folder / "coverage.json"
            manifest_path = folder / "manifest.json"
            for item in iter_jsonl(observations):
                if (
                    isinstance(item, Mapping)
                    and item.get("schema_version") == CANDIDATE_SCHEMA_VERSION
                ):
                    candidates.append(dict(item))
            coverage = read_json(coverage_path) if coverage_path.is_file() else {}
            if isinstance(coverage, Mapping) and coverage:
                coverages.append(dict(coverage))
            manifest = read_json(manifest_path) if manifest_path.is_file() else {}
            revisions.append({
                "extractor_id": extractor_id,
                "source_content_hash": manifest.get("source_content_hash"),
                "artifact_fingerprint": manifest.get("artifact_fingerprint"),
                "coverage_fingerprint": manifest.get("coverage_fingerprint"),
                "candidate_count": manifest.get("candidate_count"),
            })
        return {
            "candidates": candidates,
            "coverages": coverages,
            "revision_hash": canonical_hash(revisions),
        }


def _companion_roots(root: Path) -> list[Path]:
    name = root.name
    parent = root.parent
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
            if candidate.is_dir() and candidate.resolve() != root.resolve():
                found.append(candidate)
    return found


def _infer_discipline(root: Path) -> str:
    name = root.name.casefold()
    if "architecture" in name:
        return "architecture"
    if "structure" in name:
        return "structure"
    return "unknown"


def _load_storey_payloads(root: Path) -> list[dict[str, Any]]:
    packs: list[dict[str, Any]] = []
    for folder in (root, *_companion_roots(root)):
        path = folder / "components" / "storey_height" / "observations.json"
        loaded = read_json(path) if path.is_file() else {}
        if not isinstance(loaded, Mapping) or not loaded:
            continue
        packs.append({
            "discipline": _infer_discipline(folder),
            "root_name": folder.name,
            "payload": dict(loaded),
        })
    return packs


def _load_index_bubbles(root: Path) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for folder in (root, *_companion_roots(root)):
        discipline = _infer_discipline(folder)
        crossref = folder / "components" / "index_crossref" / "observations.json"
        payload = read_json(crossref) if crossref.is_file() else {}
        bubbles = payload.get("bubbles") if isinstance(payload, Mapping) else []
        for item in bubbles or ():
            if not isinstance(item, Mapping):
                continue
            key = (
                str(item.get("source_record_id") or ""),
                str(item.get("occurrence_id") or ""),
                str(item.get("mark") or ""),
            )
            if key in seen:
                continue
            seen.add(key)
            row = dict(item)
            row.setdefault("discipline", discipline)
            found.append(row)
        if bubbles:
            continue
        for item in iter_jsonl(folder / "components" / "index_bubble" / "observations.jsonl"):
            if not isinstance(item, Mapping):
                continue
            key = (
                str(item.get("source_record_id") or ""),
                str(item.get("occurrence_id") or ""),
                str(item.get("mark") or ""),
            )
            if key in seen:
                continue
            seen.add(key)
            row = dict(item)
            row.setdefault("discipline", discipline)
            found.append(row)
    return found


def _load_sheet_numbers(root: Path) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    for folder in (root, *_companion_roots(root)):
        discipline = _infer_discipline(folder)
        path = folder / "documents" / "documents.jsonl"
        if path.is_file():
            for item in iter_jsonl(path):
                if not isinstance(item, Mapping) or item.get("object_type") != "Sheet":
                    continue
                drawing = str(item.get("drawing_number") or "").strip().upper()
                if not drawing or drawing in seen:
                    continue
                seen.add(drawing)
                found.append({
                    "drawing_number": drawing,
                    "title": item.get("title"),
                    "discipline": discipline,
                    "root_name": folder.name,
                })
            continue
        for item in _sheet_rows(folder):
            drawing = str(item.get("drawing_id") or "").strip().upper()
            if not drawing or drawing in seen:
                continue
            seen.add(drawing)
            found.append({
                "drawing_number": drawing,
                "title": item.get("title"),
                "discipline": discipline,
                "root_name": folder.name,
            })
    return found


def compiler_catalog_hash(root: Path) -> str:
    items: list[dict[str, Any]] = []
    if root.is_dir():
        for path in sheet_package_paths(root):
            stat = path.stat()
            items.append({
                "kind": "sheet_package",
                "name": path.name,
                "size": int(stat.st_size),
                "mtime_ns": int(stat.st_mtime_ns),
            })
        for path in list_geometry_files(root):
            stat = path.stat()
            items.append({
                "kind": "geometry",
                "name": path.name,
                "size": int(stat.st_size),
                "mtime_ns": int(stat.st_mtime_ns),
            })
    return canonical_hash(items)


_SNAPSHOT_MAX = 8
_SNAPSHOTS: OrderedDict[tuple[str, str], "_CatalogSnapshot"] = OrderedDict()


class _CatalogSnapshot:
    __slots__ = (
        "catalog_hash", "sheets", "headers", "paths", "workspace",
        "ladder", "detected", "regions", "region_headers",
        "axis_observations", "axis_assembly", "grid_axes",
        "annotation_observations",
        "rebar_notation", "storey_payloads", "table_observations",
        "column_observations", "index_bubbles", "sheet_numbers",
        "elevation_marks", "door_window_schedule",
    )

    def __init__(
        self,
        catalog_hash: str,
        sheets: list[dict[str, Any]],
        headers: dict[str, dict[str, Any]],
        paths: dict[str, Path],
        workspace: dict[str, Any],
        ladder: tuple[Mapping[str, Any], ...],
        detected: tuple[Mapping[str, Any], ...],
    ) -> None:
        self.catalog_hash = catalog_hash
        self.sheets = sheets
        self.headers = headers
        self.paths = paths
        self.workspace = workspace
        self.ladder = ladder
        self.detected = detected
        self.regions: dict[str, list[dict[str, Any]]] = {}
        self.region_headers: dict[tuple[str, str], dict[str, Any]] = {}
        self.axis_observations: tuple[Mapping[str, Any], ...] | None = None
        self.axis_assembly: dict[str, Any] | None = None
        self.grid_axes: tuple[Mapping[str, Any], ...] | None = None
        self.annotation_observations: tuple[Mapping[str, Any], ...] | None = None
        self.rebar_notation: tuple[Mapping[str, Any], ...] | None = None
        self.storey_payloads: tuple[Mapping[str, Any], ...] | None = None
        self.table_observations: tuple[Mapping[str, Any], ...] | None = None
        self.column_observations: tuple[Mapping[str, Any], ...] | None = None
        self.index_bubbles: tuple[Mapping[str, Any], ...] | None = None
        self.sheet_numbers: tuple[Mapping[str, Any], ...] | None = None
        self.elevation_marks: tuple[Mapping[str, Any], ...] | None = None
        self.door_window_schedule: tuple[Mapping[str, Any], ...] | None = None


def _catalog_snapshot(root: Path) -> _CatalogSnapshot:
    digest = compiler_catalog_hash(root)
    key = (str(root), digest)
    cached = _SNAPSHOTS.get(key)
    if cached is not None:
        _SNAPSHOTS.move_to_end(key)
        return cached
    snap = _build_catalog_snapshot(root, digest)
    _SNAPSHOTS[key] = snap
    _SNAPSHOTS.move_to_end(key)
    while len(_SNAPSHOTS) > _SNAPSHOT_MAX:
        _SNAPSHOTS.popitem(last=False)
    return snap


def _build_catalog_snapshot(root: Path, digest: str) -> _CatalogSnapshot:
    titles = load_sheet_titles(root) if root.is_dir() else {}
    workspace = load_workspace(root) if root.is_dir() else {}
    sheets: list[dict[str, Any]] = []
    headers: dict[str, dict[str, Any]] = {}
    paths: dict[str, Path] = {}
    if root.is_dir():
        for path in sheet_package_paths(root):
            header = load_sheet_header(path)
            drawing_id = _drawing_id_from_header(header, path)
            if drawing_id and drawing_id not in paths:
                paths[drawing_id] = path
                headers[drawing_id] = dict(header)
            geos = list_geometry_files(root, drawing_id)
            kind, region_id = default_view(root, drawing_id, geos)
            title = str(header.get("title") or "").strip() or titles.get(drawing_id) or drawing_id
            sheets.append({
                "drawing_id": drawing_id,
                "sheet_id": str(header.get("sheet_id") or "") or None,
                "title": title,
                "entity_count": int(header.get("entity_count") or 0),
                "has_sheet_png": preview_png(root, drawing_id).is_file(),
                "working_set_count": len(geos),
                "default_kind": kind,
                "default_region_id": region_id,
                "view_channels": _view_channels(header),
            })
    ladder = tuple(iter_jsonl(root / "components" / "title_block_ladder" / "recovered_fields.jsonl"))
    detected = tuple(iter_jsonl(root / "documents" / "regions.jsonl"))
    return _CatalogSnapshot(digest, sheets, headers, paths, workspace, ladder, detected)


def _view_channels(record: Mapping[str, Any]) -> list[str]:
    """图名开出的构件通道。哪几个候选构建器为这一页开工由它决定，
    所以要跟着页一起入账，下游才问得出「这页为什么没有构件」。"""

    raw = record.get("view_channels")
    if not isinstance(raw, (list, tuple)):
        return []
    return [str(item) for item in raw if str(item)]


def _load_working_regions(root: Path, drawing: str) -> list[dict[str, Any]]:
    regions: list[dict[str, Any]] = []
    for path in list_geometry_files(root, drawing):
        region_id = region_id_from_geometry(drawing, path)
        header = read_json_prefix(path, "entities")
        label = str(header.get("region") or "").strip() or region_id
        regions.append({
            "region_id": region_id,
            "label": label,
            "in_count": int(header.get("in_count") or 0),
        })
    return regions


def make_sheet_census_executor(intake_port: IntakeCatalogPort | None = None):
    port = intake_port if intake_port is not None else NullIntakeCatalogPort()

    def execute_sheet_census(
        parameters: Mapping[str, Any], context: Any
    ) -> dict[str, Any]:
        del parameters
        available = bool(getattr(port, "available", True))
        payload = dict(port.list_sheets() or {})
        sheets = [
            dict(item) for item in (payload.get("sheets") or ())
            if isinstance(item, Mapping)
        ]
        if not available:
            return {
                "emitted_fact_refs": [],
                "warnings": ["compiler_catalog_unavailable"],
                "count": 0,
                "sheet_count": 0,
                "labels": [],
            }
        writer = getattr(context, "writer", None)
        if writer is None:
            raise RuntimeError("Ground writer is absent for extract.sheet_census")
        warnings: list[str] = []
        truncated = len(sheets) > CENSUS_MAX_SHEETS
        if truncated:
            sheets = sheets[:CENSUS_MAX_SHEETS]
            warnings.append("result_size_truncated")
        scope = _context_scope(context)
        revision_hash = _port_revision_hash(port)
        workspace = dict(port.workspace_meta() or {})
        building = str(workspace.get("building_name") or "").strip() or None
        disciplines = [
            str(item) for item in (workspace.get("disciplines") or ()) if str(item).strip()
        ]
        drawing_ids = [
            str(item.get("drawing_id") or "").strip()
            for item in sheets if str(item.get("drawing_id") or "").strip()
        ]
        pending: list[dict[str, Any]] = [{
            "stable_key": stable_id("ground.sheet_inventory", scope.project_ref, "census"),
            "scope": scope,
            "fact_kind": "sheet_inventory",
            "value": {
                "sheet_count": len(drawing_ids),
                "drawing_ids": drawing_ids,
                "building_name": building,
                "project_disciplines": disciplines,
            },
            "source_revision_hash": revision_hash,
        }]
        catalog_meta: list[dict[str, Any]] = []
        for sheet in sheets:
            drawing_id = str(sheet.get("drawing_id") or "").strip()
            if not drawing_id:
                continue
            catalog_meta.append({
                "drawing_id": drawing_id,
                "title": str(sheet.get("title") or drawing_id),
                "entity_count": int(sheet.get("entity_count") or 0),
                "working_set_count": int(sheet.get("working_set_count") or 0),
            })
            pending.append({
                "stable_key": stable_id("ground.sheet_catalog", scope.project_ref, drawing_id),
                "scope": scope,
                "fact_kind": "sheet_catalog",
                "value": {
                    "drawing_id": drawing_id,
                    "title": str(sheet.get("title") or drawing_id),
                    "entity_count": int(sheet.get("entity_count") or 0),
                    "default_kind": str(sheet.get("default_kind") or "unavailable"),
                    "default_region_id": sheet.get("default_region_id"),
                    "has_sheet_png": bool(sheet.get("has_sheet_png")),
                    "working_set_count": int(sheet.get("working_set_count") or 0),
                    "sheet_id": str(sheet.get("sheet_id") or sheet.get("sheet_ref") or "") or None,
                    "view_channels": _view_channels(sheet),
                },
                "source_revision_hash": revision_hash,
            })
        written = _append_facts(writer, context, pending)
        inventory_ref, inventory_reused = written[0]
        emitted = [inventory_ref]
        reused_count = int(inventory_reused)
        labels: list[str] = []
        items: list[dict[str, Any]] = []
        for meta, (catalog_ref, catalog_reused) in zip(catalog_meta, written[1:]):
            labels.append(meta["drawing_id"])
            emitted.append(catalog_ref)
            reused_count += int(catalog_reused)
            items.append({**meta, "fact_ref": catalog_ref})
        return _safe_result({
            "emitted_fact_refs": emitted,
            "warnings": warnings,
            "count": len(drawing_ids),
            "sheet_count": len(drawing_ids),
            "labels": labels,
            "reused_count": reused_count,
            "reused": bool(emitted) and reused_count == len(emitted),
            "items": items,
            "sheets": items,
        })

    execute_sheet_census.capability_id = "extract.sheet_census"
    execute_sheet_census.enabled = True
    return execute_sheet_census


def make_region_extractor_executor(intake_port: IntakeCatalogPort | None = None):
    port = intake_port if intake_port is not None else NullIntakeCatalogPort()

    def execute_region_extractor(
        parameters: Mapping[str, Any], context: Any
    ) -> dict[str, Any]:
        available = bool(getattr(port, "available", True))
        if not available:
            return {
                "emitted_fact_refs": [],
                "warnings": ["compiler_catalog_unavailable"],
                "count": 0,
                "labels": [],
            }
        writer = getattr(context, "writer", None)
        if writer is None:
            raise RuntimeError("Ground writer is absent for extract.region_extractor")
        requested_drawing, page, requested_limit = _region_page_args(parameters)
        limit = min(requested_limit, REGION_MAX_LIMIT)
        scope_drawing = _scope_drawing_id(context)
        scope = _context_scope(context)
        revision_hash = _port_revision_hash(port)
        warnings: list[str] = []
        sheets = _port_sheets(port)
        sheet_ids = [
            str(item.get("drawing_id") or "").strip()
            for item in sheets if str(item.get("drawing_id") or "").strip()
        ]
        return_drawing = requested_drawing or scope_drawing
        if requested_drawing and requested_drawing not in sheet_ids:
            return _safe_result({
                "emitted_fact_refs": [],
                "warnings": [
                    *limit_warnings(requested_limit, REGION_MAX_LIMIT), "unknown_drawing",
                ],
                "count": 0,
                "labels": [],
                "written_count": 0,
                "reused_count": 0,
                "reused": False,
                "page": page,
                "limit": limit,
                "sheet_counts": {},
                "drawing_id": requested_drawing,
                "items": [],
                "unit": "mm",
            })
        scan_ids = [item for item in sheet_ids if item == return_drawing] if return_drawing else list(sheet_ids)
        working_boxes: set[tuple[str, tuple[float, ...]]] = set()
        candidates: list[dict[str, Any]] = []
        for drawing_id in scan_ids:
            catalog_ref = _sheet_catalog_ref(writer, drawing_id)
            input_refs = (catalog_ref,) if catalog_ref else ()
            if not catalog_ref:
                warning = "sheet_catalog_not_yet_admitted"
                if warning not in warnings:
                    warnings.append(warning)
            for region in list((port.list_regions(drawing_id) or {}).get("regions") or ()):
                if not isinstance(region, Mapping):
                    continue
                region_id = str(region.get("region_id") or "").strip()
                if not region_id:
                    continue
                header = dict(port.region_header(drawing_id, region_id) or {})
                box = _bbox4(header.get("world_xyxy") or header.get("frame_bbox") or header.get("bbox"))
                if box is None:
                    continue
                unit = str(header.get("unit") or "mm")
                coord = (
                    header.get("coordinate_system_ref")
                    or header.get("coordinate_frame_ref")
                    or None
                )
                label = str(region.get("label") or header.get("region") or region_id)
                working_boxes.add((drawing_id, tuple(round(item, 3) for item in box)))
                candidates.append({
                    "drawing_id": drawing_id,
                    "region_id": region_id,
                    "kind": "working",
                    "label": f"{drawing_id}/{region_id}",
                    "bbox": box,
                    "unit": unit,
                    "spec": {
                        "stable_key": stable_id(
                            "ground.sheet_region", scope.project_ref, drawing_id, region_id,
                        ),
                        "scope": scope,
                        "fact_kind": "sheet_region",
                        "value": {
                            "drawing_id": drawing_id,
                            "region_id": region_id,
                            "label": label,
                            "bbox": box,
                            "in_count": int(region.get("in_count") or header.get("in_count") or 0),
                        },
                        "source_revision_hash": revision_hash,
                        "input_refs": input_refs,
                        "unit": unit,
                        "coordinate_system_ref": str(coord) if coord else None,
                    },
                })
        detected_rows = port.detected_region_rows() or ()
        for row in detected_rows:
            if not isinstance(row, Mapping):
                continue
            drawing_id = _detected_drawing_id(row)
            if return_drawing and drawing_id != return_drawing:
                continue
            if drawing_id and drawing_id not in scan_ids:
                continue
            box = _bbox4(row.get("bbox"))
            region_id = str(row.get("region_id") or row.get("name") or "").strip()
            kind = str(row.get("region_type") or row.get("kind") or "").strip()
            if not drawing_id or box is None or not region_id:
                continue
            signature = (drawing_id, tuple(round(item, 3) for item in box))
            if signature in working_boxes:
                continue
            catalog_ref = _sheet_catalog_ref(writer, drawing_id)
            unit = str(row.get("unit") or "mm")
            candidates.append({
                "drawing_id": drawing_id,
                "region_id": region_id,
                "kind": "detected",
                "label": f"{drawing_id}/{region_id}",
                "bbox": box,
                "unit": unit,
                "spec": {
                    "stable_key": stable_id(
                        "ground.detected_sheet_region", scope.project_ref, drawing_id, region_id,
                    ),
                    "scope": scope,
                    "fact_kind": "detected_sheet_region",
                    "value": {
                        "drawing_id": drawing_id,
                        "region_id": region_id,
                        "kind": kind or "unknown",
                        "bbox": box,
                    },
                    "source_revision_hash": revision_hash,
                    "input_refs": (catalog_ref,) if catalog_ref else (),
                    "unit": unit,
                },
            })
        candidates.sort(key=lambda item: (item["drawing_id"], item["kind"], item["region_id"]))
        start = (page - 1) * limit
        chunk = candidates[start:start + limit]
        sheet_counts: dict[str, int] = {}
        for item in candidates:
            drawing_id = str(item["drawing_id"])
            sheet_counts[drawing_id] = sheet_counts.get(drawing_id, 0) + 1
        written = _append_facts(writer, context, [item["spec"] for item in chunk])
        reused_count = 0
        for item, (ref, reused) in zip(chunk, written):
            item["ref"] = ref
            reused_count += int(reused)
        more = start + limit < len(candidates)
        payload: dict[str, Any] = {
            "emitted_fact_refs": [str(item["ref"]) for item in chunk],
            "warnings": [
                *limit_warnings(
                    requested_limit, REGION_MAX_LIMIT,
                    more=f"继续翻页请用 page = {page + 1}。" if more else "",
                ),
                *warnings,
            ],
            "count": len(candidates),
            "labels": [str(item["label"]) for item in chunk],
            "written_count": len(chunk),
            "reused_count": reused_count,
            "reused": bool(chunk) and reused_count == len(chunk),
            "page": page,
            "limit": limit,
            "sheet_counts": sheet_counts,
        }
        if return_drawing:
            payload["drawing_id"] = return_drawing
        if more:
            payload["next_page"] = page + 1
        payload["items"] = [
            {
                "drawing_id": item["drawing_id"],
                "region_id": item["region_id"],
                "kind": item["kind"],
                "label": item["label"],
                "fact_ref": item["ref"],
                "bbox": item.get("bbox"),
                "unit": item.get("unit") or "mm",
            }
            for item in chunk
        ]
        payload["unit"] = "mm"
        return _safe_result(payload)

    execute_region_extractor.capability_id = "extract.region_extractor"
    execute_region_extractor.enabled = True
    return execute_region_extractor


def make_title_block_extractor_executor(intake_port: IntakeCatalogPort | None = None):
    port = intake_port if intake_port is not None else NullIntakeCatalogPort()

    def execute_title_block_extractor(
        parameters: Mapping[str, Any], context: Any
    ) -> dict[str, Any]:
        del parameters
        available = bool(getattr(port, "available", True))
        if not available:
            return {
                "emitted_fact_refs": [],
                "warnings": ["compiler_catalog_unavailable"],
                "count": 0,
                "labels": [],
            }
        writer = getattr(context, "writer", None)
        if writer is None:
            raise RuntimeError("Ground writer is absent for extract.title_block_extractor")
        scope = _context_scope(context)
        revision_hash = _port_revision_hash(port)
        ladder = _ladder_by_drawing(port.title_ladder_rows())
        contexts = _contexts_by_drawing(port)
        pending: list[dict[str, Any]] = []
        item_meta: list[dict[str, Any]] = []
        labels: list[str] = []
        for sheet in _port_sheets(port):
            drawing_id = str(sheet.get("drawing_id") or "").strip()
            if not drawing_id:
                continue
            header = dict(port.sheet_header(drawing_id) or {})
            context_row = contexts.get(drawing_id) or {}
            recovered = ladder.get(drawing_id) or {}
            title, drawing_number, discipline, scale, field_source = _merge_title_fields(
                recovered, header, context_row, drawing_id,
            )
            labels.append(title or drawing_id)
            catalog_ref = _sheet_catalog_ref(writer, drawing_id)
            field_refs = _title_field_refs(header, drawing_id, title, drawing_number)
            cited = [
                str(entry["compiler_ref"])
                for entries in field_refs.values()
                for entry in entries
                if entry.get("compiler_ref")
            ]
            value: dict[str, Any] = {
                "drawing_id": drawing_id,
                "drawing_number": drawing_number,
                "sheet_no": drawing_number or drawing_id,
                "title": title,
                "sheet_name": title,
                "discipline": discipline,
                "scale": scale,
                "field_source": field_source,
            }
            if field_refs:
                value["field_refs"] = field_refs
                value["source_refs"] = sorted(dict.fromkeys(cited))
            pending.append({
                "stable_key": stable_id("ground.title_block", scope.project_ref, drawing_id),
                "scope": scope,
                "fact_kind": "title_block",
                "value": value,
                "source_revision_hash": revision_hash,
                "input_refs": tuple(
                    dict.fromkeys([*( (catalog_ref,) if catalog_ref else () ), *cited])
                ),
            })
            item_meta.append({
                "drawing_id": drawing_id,
                "title": title,
                "sheet_name": title,
                "drawing_number": drawing_number,
                "sheet_no": drawing_number or drawing_id,
                "discipline": discipline,
                "scale": scale,
                "field_source": field_source,
            })
        written = _append_facts(writer, context, pending)
        emitted = [ref for ref, _reused in written]
        items = [
            {**meta, "fact_ref": ref}
            for meta, (ref, _reused) in zip(item_meta, written)
        ]
        fields = {}
        if items:
            fields = {
                key: items[0].get(key)
                for key in (
                    "title", "sheet_name", "drawing_number", "sheet_no",
                    "discipline", "scale", "field_source",
                )
                if items[0].get(key) not in (None, "")
            }
        return _safe_result({
            "emitted_fact_refs": emitted,
            "warnings": [],
            "count": len(emitted),
            "labels": labels,
            "items": items,
            "fields": fields,
        })

    execute_title_block_extractor.capability_id = "extract.title_block_extractor"
    execute_title_block_extractor.enabled = True
    return execute_title_block_extractor


def _sheet_rows(root: Path) -> list[dict[str, Any]]:
    if not root.is_dir():
        return []
    return [dict(item) for item in _catalog_snapshot(root).sheets]


def _drawing_id_from_header(header: Mapping[str, Any], path: Path) -> str:
    drawing_id = str(header.get("drawing_number") or "").strip()
    if drawing_id:
        return drawing_id
    stem = path.stem
    if stem.startswith(SHEET_PACKAGE_PREFIX):
        return stem[len(SHEET_PACKAGE_PREFIX):]
    return stem


def _port_sheets(port: IntakeCatalogPort) -> list[dict[str, Any]]:
    payload = dict(port.list_sheets() or {})
    return [
        dict(item) for item in (payload.get("sheets") or ())
        if isinstance(item, Mapping) and str(item.get("drawing_id") or "").strip()
    ]


def _port_revision_hash(port: Any) -> str:
    hasher = getattr(port, "catalog_revision_hash", None)
    if callable(hasher):
        return str(hasher())
    return canonical_hash({"port": type(port).__name__, "available": bool(getattr(port, "available", False))})


def _append_facts(
    writer: Any,
    context: Any,
    specs: Sequence[Mapping[str, Any]],
) -> list[tuple[str, bool]]:
    if not specs:
        return []
    batch = getattr(writer, "append_facts", None)
    if callable(batch):
        payloads: list[dict[str, Any]] = []
        for spec in specs:
            fields = writer.next_revision_fields(str(spec["stable_key"]))
            payloads.append({**dict(spec), **fields})
        return list(batch(payloads, context=context))
    return [_append_fact(writer, context, **dict(spec)) for spec in specs]


def _append_fact(
    writer: Any,
    context: Any,
    *,
    stable_key: str,
    scope: Any,
    fact_kind: str,
    value: Mapping[str, Any],
    source_revision_hash: str,
    input_refs: tuple[str, ...] = (),
    evidence_refs: tuple[str, ...] = (),
    unit: str | None = None,
    coordinate_system_ref: str | None = None,
) -> tuple[str, bool]:
    latest = writer.latest_fact(stable_key)
    fields = writer.next_revision_fields(stable_key)
    receipt = writer.append_fact(
        context=context,
        stable_key=stable_key,
        scope=scope,
        fact_kind=fact_kind,
        value=dict(value),
        source_revision_hash=source_revision_hash,
        input_refs=input_refs,
        evidence_refs=evidence_refs,
        unit=unit,
        coordinate_system_ref=coordinate_system_ref,
        **fields,
    )
    ref = receipt[0][0]
    reused = latest is not None and ref == str(latest.to_record()["record_id"])
    return ref, reused


def _region_page_args(parameters: Mapping[str, Any]) -> tuple[str, int, int]:
    """drawing, page and the requested limit; the executor serves at most REGION_MAX_LIMIT."""

    drawing = str(parameters.get("drawing_id") or "").strip()
    try:
        page = int(parameters.get("page") or 1)
    except (TypeError, ValueError):
        page = 1
    try:
        limit = int(parameters.get("limit") or REGION_DEFAULT_LIMIT)
    except (TypeError, ValueError):
        limit = REGION_DEFAULT_LIMIT
    if page < 1:
        page = 1
    return drawing, page, max(1, limit)


def _scope_drawing_id(context: Any) -> str:
    scope = _context_scope(context)
    raw = str(getattr(scope, "drawing_ref", None) or "").strip()
    if raw.startswith("drawing:"):
        return raw.split(":", 1)[1].strip()
    return raw


def _sheet_catalog_ref(writer: Any, drawing_id: str) -> str | None:
    if writer is None:
        return None
    for fact in writer.facts_of_kind("sheet_catalog"):
        payload = fact.value if isinstance(fact.value, Mapping) else {}
        if str(payload.get("drawing_id") or "") == drawing_id:
            return str(fact.to_record()["record_id"])
    return None


def _context_scope(context: Any) -> Any:
    scope = getattr(context, "scope", None)
    if scope is not None:
        return scope
    action = getattr(context, "action", None)
    return getattr(action, "scope", None)


def _bbox4(value: Any) -> list[float] | None:
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    try:
        return [float(item) for item in value]
    except (TypeError, ValueError):
        return None


def _detected_drawing_id(row: Mapping[str, Any]) -> str:
    for key in ("drawing_number", "drawing_id"):
        text = str(row.get(key) or "").strip()
        if text:
            return text
    region_id = str(row.get("region_id") or "")
    parts = region_id.split(":")
    if len(parts) >= 4 and parts[0] == "region":
        return parts[2]
    return ""


def _is_llm_ladder_row(row: Mapping[str, Any]) -> bool:
    if str(row.get("task") or "") == LLM_TITLE_TASK:
        return True
    if str(row.get("strategy") or "").casefold() == "llm":
        return True
    blob = json.dumps(row, ensure_ascii=False)
    return LLM_TITLE_TASK in blob


def _ladder_by_drawing(rows: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, str]]:
    grouped: dict[str, dict[str, str]] = {}
    for row in rows:
        if not isinstance(row, Mapping) or _is_llm_ladder_row(row):
            continue
        drawing = str(
            row.get("drawing_id")
            or row.get("drawing_number")
            or row.get("NUMB")
            or ""
        ).strip()
        field = str(row.get("field") or row.get("fieldname") or row.get("name") or "").strip()
        raw_value = row.get("value")
        if raw_value is None:
            raw_value = row.get("text")
        text = str(raw_value).strip() if raw_value is not None else ""
        if not drawing:
            continue
        bucket = grouped.setdefault(drawing, {})
        mapped = _ladder_field_name(field)
        if mapped and text:
            bucket.setdefault(mapped, text)
        for key in ("title", "drawing_title", "drawing_number", "discipline", "scale"):
            extra = row.get(key)
            if extra is not None and str(extra).strip():
                bucket.setdefault(key if key != "drawing_title" else "title", str(extra).strip())
    return grouped


def _ladder_field_name(field: str) -> str:
    lowered = field.casefold()
    aliases = {
        "title": "title",
        "drawing_title": "title",
        "name1": "title",
        "drawing_number": "drawing_number",
        "numb": "drawing_number",
        "discipline": "discipline",
        "scale": "scale",
    }
    return aliases.get(lowered, "")


def _contexts_by_drawing(port: IntakeCatalogPort) -> dict[str, Mapping[str, Any]]:
    getter = getattr(port, "sheet_context_rows", None)
    rows: Sequence[Mapping[str, Any]]
    if callable(getter):
        rows = getter()
    else:
        root = getattr(port, "root", None)
        if isinstance(root, Path):
            rows = iter_jsonl(root / "documents" / "sheet_contexts.jsonl")
        else:
            rows = ()
    found: dict[str, Mapping[str, Any]] = {}
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        drawing = str(row.get("drawing_number") or row.get("drawing_id") or "").strip()
        if drawing and drawing not in found:
            found[drawing] = row
    return found


def _title_field_refs(
    header: Mapping[str, Any],
    drawing_id: str,
    title: str,
    drawing_number: str | None,
) -> dict[str, list[dict[str, Any]]]:
    """The entities behind the title block's values, one list per field.

    Cross-checking a drawing against a construction document has to answer
    "read off which entity", so a field cites its own texts rather than sharing
    one bag of evidence with the sheet. A field is only cited when the value
    being written is the one the frame stated: a number recovered by the ladder
    or inherited from a sheet context was not read off these texts, and saying
    it was would be worse than saying nothing.
    """

    stated = header.get("title_block_refs")
    if not isinstance(stated, Mapping):
        return {}
    claimed = {
        "title": str(header.get("title") or "").strip() == str(title or "").strip(),
        "drawing_number": (
            str(header.get("title_block_drawing_number") or "").strip()
            == str(drawing_number or "").strip()
        ),
    }
    refs: dict[str, list[dict[str, Any]]] = {}
    for field, records in stated.items():
        if not claimed.get(str(field)) or not isinstance(records, Sequence):
            continue
        cited = []
        for record in records:
            if not isinstance(record, Mapping):
                continue
            handle = str(record.get("handle") or "").strip()
            entry = {
                "handle": handle or None,
                "cad_entity": cad_entity_key(drawing_id, handle) if handle else None,
                "compiler_ref": record.get("source_record_id"),
                "text": record.get("text"),
            }
            cited.append({key: value for key, value in entry.items() if value is not None})
        if cited:
            refs[str(field)] = cited
    return refs


def _merge_title_fields(
    recovered: Mapping[str, str],
    header: Mapping[str, Any],
    context_row: Mapping[str, Any],
    drawing_id: str,
) -> tuple[str, str | None, str, str | None, str]:
    title = ""
    drawing_number: str | None = None
    discipline = "unknown"
    scale: str | None = None
    field_source = "sheet_package"
    if recovered:
        title = str(recovered.get("title") or "").strip()
        drawing_number = str(recovered.get("drawing_number") or "").strip() or None
        if str(recovered.get("discipline") or "").strip():
            discipline = str(recovered["discipline"]).strip()
        if str(recovered.get("scale") or "").strip():
            scale = str(recovered["scale"]).strip()
        field_source = "ladder_recovered"
    if not title:
        title = str(header.get("title") or "").strip()
        if title and field_source != "ladder_recovered":
            field_source = "sheet_package"
    if not drawing_number:
        # What the title block states beats the page key: the key is a frame
        # token whenever the title block could not be read, and echoing it here
        # reads as a successful extraction when nothing was extracted.
        drawing_number = str(header.get("title_block_drawing_number") or "").strip() or None
    if not drawing_number:
        drawing_number = (
            str(context_row.get("title_block_drawing_number") or "").strip() or None
        )
    if not drawing_number:
        drawing_number = str(header.get("drawing_number") or "").strip() or None
    if scale is None and header.get("scale_factor") is not None:
        scale = str(header.get("scale_factor")).strip() or None
        if field_source != "ladder_recovered":
            field_source = "sheet_package"
    if not title:
        title = str(context_row.get("original_title") or "").strip()
        if title:
            field_source = "sheet_context"
    if scale is None and context_row.get("scale"):
        scale = str(context_row.get("scale")).strip() or None
    if not title:
        title = drawing_id
    if field_source not in FIELD_SOURCES:
        field_source = "sheet_package"
    return title, drawing_number, discipline, scale, field_source


def _safe_result(payload: Mapping[str, Any]) -> dict[str, Any]:
    encoded = json.dumps(payload, ensure_ascii=False)
    for token in ("png_url", '"path"', "geometry_relpath"):
        if token in encoded:
            raise ValueError(f"intake result leaked forbidden token {token}")
    return dict(payload)


__all__ = [
    "CompilerIntakeCatalogPort",
    "IntakeCatalogPort",
    "NullIntakeCatalogPort",
    "compiler_catalog_hash",
    "make_region_extractor_executor",
    "make_sheet_census_executor",
    "make_title_block_extractor_executor",
]
