"""发现、拓扑排序、冻结过滤。不做目录自动扫描。"""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from cdm_ir.disciplines.registry import FROZEN_DISCIPLINES, is_frozen_discipline
from cdm_ir.extractors.manifests import (
    ARCHITECTURE_EXTRACTOR_IDS,
    CANDIDATE_KIND_TO_EXTRACTOR,
    COMMON_ALREADY_UNIT_IDS,
    COMMON_CLASSIFIER_IDS,
    COMMON_EMBEDDED_IDS,
    COMMON_PIPELINE_MANIFESTS,
    EMBEDDED_PIPELINE_IDS,
    ExtractorManifest,
    IDENTITY_EXTRACTOR_IDS,
    KNOWN_LAYER_KEYS,
    STRUCTURE_EXTRACTOR_IDS,
    STRUCTURE_SPECIALIST_EXTRACTOR_IDS,
    normalize_manifest,
    pipeline_code_paths,
    unknown_consumes,
)
from cdm_ir.evidence.compat import (
    consumed_presenter_fingerprint,
    enrich_identity_record,
    sha256_file,
    stamp_page_contract,
    try_open_presenter,
    try_sheet,
    write_artifact_manifest,
)

_DISCIPLINE_RANK = {
    "common": 0,
    "structure": 1,
    "architecture": 2,
}


class ExtractorRegistryError(RuntimeError):
    """注册表不合法：环、未知 consumes、隐式扫描到的 id。"""


@dataclass(frozen=True, slots=True)
class IdentityRun:
    """L3 身份收集入口。结构先跑（与今日 builder 顺序相同）。"""

    discipline: str
    mode: str


def _explicit_ids() -> tuple[str, ...]:
    return (
        COMMON_ALREADY_UNIT_IDS
        + COMMON_EMBEDDED_IDS
        + COMMON_CLASSIFIER_IDS
        + STRUCTURE_EXTRACTOR_IDS
        + ARCHITECTURE_EXTRACTOR_IDS
    )


def _collect_raw_manifests() -> list[Mapping[str, Any]]:
    raw: list[Mapping[str, Any]] = list(COMMON_PIPELINE_MANIFESTS)
    from cdm_ir.extractors.common import COMMON_EMBEDDED_MANIFESTS
    from cdm_ir.disciplines.architecture.extractors import EXTRACTOR_MANIFESTS as arch
    from cdm_ir.disciplines.structure.extractors import EXTRACTOR_MANIFESTS as struct

    raw.extend(COMMON_EMBEDDED_MANIFESTS)
    raw.extend(struct)
    raw.extend(arch)
    return raw


def _load_manifests() -> tuple[ExtractorManifest, ...]:
    by_id: dict[str, ExtractorManifest] = {}
    for raw in _collect_raw_manifests():
        manifest = normalize_manifest(raw)
        if manifest.id in by_id:
            raise ExtractorRegistryError(f"duplicate extractor id: {manifest.id}")
        by_id[manifest.id] = manifest
    expected = _explicit_ids()
    extra = set(by_id) - set(expected)
    missing = [item for item in expected if item not in by_id]
    if extra:
        raise ExtractorRegistryError(
            f"extractor id not in explicit registry tuple: {sorted(extra)}"
        )
    if missing:
        raise ExtractorRegistryError(f"explicit extractor id missing manifest: {missing}")
    return tuple(by_id[item] for item in expected)


EXTRACTORS: tuple[ExtractorManifest, ...] = _load_manifests()
_BY_ID = {item.id: item for item in EXTRACTORS}


def get_manifest(extractor_id: str) -> ExtractorManifest:
    try:
        return _BY_ID[extractor_id]
    except KeyError as error:
        raise KeyError(f"unknown extractor: {extractor_id}") from error


def all_extractor_ids() -> tuple[str, ...]:
    return tuple(item.id for item in EXTRACTORS)


def is_frozen_extractor(manifest: ExtractorManifest) -> bool:
    if is_frozen_discipline(manifest.discipline):
        return True
    return any(is_frozen_discipline(item) for item in manifest.frozen_if_discipline)


def active_extractors(
    *,
    include_classifiers: bool = True,
    include_already_unit: bool = True,
    disciplines: Sequence[str] | None = None,
) -> tuple[ExtractorManifest, ...]:
    wanted = None if disciplines is None else set(disciplines)
    found: list[ExtractorManifest] = []
    for manifest in EXTRACTORS:
        if is_frozen_extractor(manifest):
            continue
        if wanted is not None and manifest.discipline not in wanted and manifest.discipline != "common":
            continue
        if manifest.status == "classifier" and not include_classifiers:
            continue
        if manifest.status == "already_unit" and not include_already_unit:
            continue
        found.append(manifest)
    return tuple(found)


def identity_extractors(disciplines: Sequence[str] | None = None) -> tuple[ExtractorManifest, ...]:
    wanted = None if disciplines is None else set(disciplines)
    found: list[ExtractorManifest] = []
    for manifest in EXTRACTORS:
        if manifest.id not in IDENTITY_EXTRACTOR_IDS:
            continue
        if is_frozen_extractor(manifest):
            continue
        if wanted is not None and manifest.discipline not in wanted:
            continue
        found.append(manifest)
    return tuple(found)


def has_identity_extractors(discipline: str) -> bool:
    if is_frozen_discipline(discipline):
        return False
    return any(item.discipline == discipline for item in identity_extractors())


def identity_runs_for(disciplines: Sequence[str] | None) -> tuple[IdentityRun, ...]:
    """L3 收集顺序：结构（若入选）先，其余保持 ``active_disciplines`` 顺序。"""

    from cdm_ir.disciplines.registry import active_disciplines

    selected = [
        item
        for item in active_disciplines(disciplines)
        if has_identity_extractors(item)
    ]
    ordered: list[IdentityRun] = []
    if "structure" in selected:
        ordered.append(IdentityRun("structure", "structure_groups"))
    for discipline in selected:
        if discipline == "structure":
            continue
        ordered.append(IdentityRun(discipline, "candidates"))
    return tuple(ordered)


def embedded_pipeline_manifests() -> tuple[ExtractorManifest, ...]:
    return tuple(
        item
        for item in EXTRACTORS
        if item.id in EMBEDDED_PIPELINE_IDS and not is_frozen_extractor(item)
    )


def known_consume_keys() -> frozenset[str]:
    keys = set(KNOWN_LAYER_KEYS)
    keys.update(all_extractor_ids())
    return frozenset(keys)


def unknown_consumes_for(
    manifest: ExtractorManifest | None = None,
) -> dict[str, tuple[str, ...]]:
    known = known_consume_keys()
    found: dict[str, tuple[str, ...]] = {}
    targets = (manifest,) if manifest is not None else EXTRACTORS
    for item in targets:
        if item is None:
            continue
        unknown = unknown_consumes(item, known_extractor_ids=tuple(known))
        if unknown:
            found[item.id] = unknown
    return found


def validate_registry() -> None:
    unknown = unknown_consumes_for()
    if unknown:
        raise ExtractorRegistryError(f"unknown consumes: {unknown}")
    topological_order()


def topological_order(
    manifests: Sequence[ExtractorManifest] | None = None,
) -> tuple[str, ...]:
    """Kahn 排序：边来自 depends_on / consumes→emits。环报错。

    入度为 0 时 common 先于专业，其次按 EXTRACTORS 声明序。
    """

    items = tuple(manifests) if manifests is not None else EXTRACTORS
    ids = [item.id for item in items]
    id_set = set(ids)
    emits_to: dict[str, list[str]] = defaultdict(list)
    for item in items:
        for emit in item.emits:
            emits_to[emit].append(item.id)
            emits_to.setdefault(item.id, [])
            if emit == item.id:
                continue
        emits_to[item.id]
    inbound: dict[str, set[str]] = {item.id: set() for item in items}
    outbound: dict[str, set[str]] = {item.id: set() for item in items}
    for item in items:
        deps = set(item.depends_on) | set(item.consumes)
        for dep in deps:
            producers = []
            if dep in id_set:
                producers.append(dep)
            producers.extend(eid for eid in emits_to.get(dep, ()) if eid in id_set)
            for producer in producers:
                if producer == item.id:
                    continue
                inbound[item.id].add(producer)
                outbound[producer].add(item.id)
    rank = {item.id: index for index, item in enumerate(items)}
    discipline = {item.id: item.discipline for item in items}

    def sort_key(extractor_id: str) -> tuple[int, int]:
        return (
            _DISCIPLINE_RANK.get(discipline.get(extractor_id, ""), 9),
            rank.get(extractor_id, len(rank)),
        )

    ready = deque(sorted((eid for eid, preds in inbound.items() if not preds), key=sort_key))
    ordered: list[str] = []
    remaining = {eid: set(preds) for eid, preds in inbound.items()}
    while ready:
        current = ready.popleft()
        ordered.append(current)
        for child in sorted(outbound[current], key=sort_key):
            remaining[child].discard(current)
            if not remaining[child] and child not in ordered and child not in ready:
                ready.append(child)
        ready = deque(sorted(ready, key=sort_key))
    if len(ordered) != len(ids):
        leftover = [eid for eid in ids if eid not in ordered]
        raise ExtractorRegistryError(f"extractor dependency cycle: {leftover}")
    return tuple(ordered)


def overlay_fallback_ids() -> tuple[str, ...]:
    return tuple(
        item.id
        for item in EXTRACTORS
        if item.overlay == "candidates" and item.status == "embedded"
    )


def _drawing_of(record: Mapping[str, Any]) -> str:
    raw = record.get("drawing_number")
    if raw:
        return str(raw).upper()
    import re

    placement = str(record.get("view_placement_ref") or "")
    match = re.search(r":([A-Za-z0-9]+):building(?:$|:)", placement)
    if match:
        return match.group(1).upper()
    return ""


def _handle_of(ref: Any) -> str:
    text = str(ref or "").strip()
    if not text:
        return ""
    return text.rsplit(":", 1)[-1].upper()


def _presenter_circle_by_handle(presenter: Any) -> dict[str, Mapping[str, Any]]:
    found: dict[str, Mapping[str, Any]] = {}
    if presenter is None:
        return found
    from cdm_ir.evidence.compat import sheet_drawings

    for drawing in sheet_drawings(presenter):
        sheet = try_sheet(presenter, drawing)
        if sheet is None:
            continue
        for record in sheet.circles():
            handle = str(record.get("handle") or "")
            geometry = record.get("geometry") if isinstance(record.get("geometry"), Mapping) else None
            if handle and geometry and geometry.get("type") == "Circle":
                found[handle] = record
    return found


def _fill_index_bubble_geometry(
    record: dict[str, Any],
    circles: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    identity = record.get("identity") if isinstance(record.get("identity"), Mapping) else {}
    handle = _handle_of(
        record.get("source_record_id")
        or identity.get("source_record_id")
        or record.get("handle")
    )
    source = circles.get(handle)
    geometry = source.get("geometry") if isinstance(source, Mapping) else None
    if isinstance(geometry, Mapping) and geometry.get("type") == "Circle":
        try:
            radius = float(geometry.get("radius") or 0.0)
        except (TypeError, ValueError):
            radius = 0.0
        if radius > 0:
            record["radius"] = radius
            identity = dict(identity)
            nested = dict(identity.get("circle") or {}) if isinstance(identity.get("circle"), Mapping) else {}
            nested["radius"] = radius
            paper = geometry.get("paper_diameter_mm")
            if paper is not None:
                nested["paper_diameter_mm"] = paper
                record["paper_diameter_mm"] = paper
            identity["circle"] = nested
            record["identity"] = identity
    return enrich_identity_record(record)


def project_candidates_by_extractor(
    destination: str | Path,
    candidate_groups: Sequence[Mapping[str, Any]],
    *,
    storey_schedule: Mapping[str, Any] | None = None,
    level_resolution: Mapping[str, Any] | None = None,
    only_ids: Sequence[str] | None = None,
) -> dict[str, int]:
    """L3 聚合之外，按 extractor id 投影到 ``components/<id>/``。不改 jsonl 语义。"""

    root = Path(destination)
    components = root / "components"
    grouped: dict[str, dict[str, list[Mapping[str, Any]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for record in candidate_groups:
        kind = str(record.get("candidate_kind") or "")
        extractor_id = CANDIDATE_KIND_TO_EXTRACTOR.get(kind)
        if not extractor_id or extractor_id not in _BY_ID:
            continue
        if is_frozen_extractor(_BY_ID[extractor_id]):
            continue
        drawing = _drawing_of(record)
        if not drawing:
            continue
        grouped[extractor_id][drawing].append(record)
    counts: dict[str, int] = {}
    consumed = consumed_presenter_fingerprint(root)
    groups_path = root / "spatial-observations" / "candidate_groups.jsonl"
    groups_hash = sha256_file(groups_path) if groups_path.is_file() else ""
    presenter = try_open_presenter(root)
    circles = _presenter_circle_by_handle(presenter)
    selected = None if only_ids is None else set(only_ids)
    for extractor_id in EMBEDDED_PIPELINE_IDS:
        if selected is not None and extractor_id not in selected:
            continue
        if extractor_id not in _BY_ID or is_frozen_extractor(_BY_ID[extractor_id]):
            continue
        folder = components / extractor_id
        if extractor_id == "storey_height":
            if storey_schedule is None:
                continue
            folder.mkdir(parents=True, exist_ok=True)
            payload_path = folder / "observations.json"
            _write_json(payload_path, dict(storey_schedule))
            truth = root / "spatial-observations" / "storey_height_schedule.json"
            write_artifact_manifest(
                folder / "manifest.json",
                extractor_id=extractor_id,
                schema_ids=["cdm.storey_height/1.0.0"],
                artifact_path=payload_path,
                consumed=consumed,
                extra={"id": extractor_id, "status": "projected"},
                role="projection",
                projects_from=str(truth),
                source_content_hash=sha256_file(truth) if truth.is_file() else groups_hash,
            )
            counts[extractor_id] = len(storey_schedule.get("rows") or ())
            continue
        if extractor_id == "level_elevation":
            if level_resolution is None:
                continue
            folder.mkdir(parents=True, exist_ok=True)
            payload_path = folder / "observations.json"
            _write_json(payload_path, dict(level_resolution))
            truth = root / "spatial-observations" / "level_elevation_resolution.json"
            write_artifact_manifest(
                folder / "manifest.json",
                extractor_id=extractor_id,
                schema_ids=["cdm.level_elevation/1.0.0"],
                artifact_path=payload_path,
                consumed=consumed,
                extra={"id": extractor_id, "status": "projected"},
                role="projection",
                projects_from=str(truth),
                source_content_hash=sha256_file(truth) if truth.is_file() else groups_hash,
            )
            counts[extractor_id] = len(level_resolution.get("levels") or ())
            continue
        if extractor_id == "vertical_system":
            from cdm_ir.extractors.common.vertical_system import run_project_vertical_system

            summary = run_project_vertical_system(root)
            counts[extractor_id] = int(summary.get("storey_count") or 0)
            continue
        if extractor_id == "index_bubble":
            from cdm_ir.extractors.common.index_bubble import run_project_index_bubble

            by_drawing = grouped.get(extractor_id) or {}
            enriched: dict[str, list[dict[str, Any]]] = {}
            for drawing, items in by_drawing.items():
                enriched[drawing] = [
                    _fill_index_bubble_geometry(dict(item), circles) for item in items
                ]
            summary = run_project_index_bubble(root, enriched)
            counts[extractor_id] = int(summary.get("record_count") or 0)
            continue
        if extractor_id == "index_crossref":
            from cdm_ir.extractors.common.index_crossref import run_project_index_crossref

            summary = run_project_index_crossref(root)
            counts[extractor_id] = int(summary.get("bound_links") or 0)
            continue
        if extractor_id == "legend":
            from cdm_ir.extractors.common.legend import run_project_legend

            summary = run_project_legend(root)
            counts[extractor_id] = int(summary.get("record_count") or 0)
            continue
        if extractor_id == "slab_extractor":
            from cdm_ir.disciplines.structure.extractors.slab_projection import (
                run_project_slab_projection,
            )

            slab_candidates = [
                dict(item)
                for items in (grouped.get(extractor_id) or {}).values()
                for item in items
            ]
            summary = run_project_slab_projection(root, slab_candidates)
            counts[extractor_id] = int(summary.get("record_count") or 0)
            continue
        if extractor_id == "column_extractor":
            from cdm_ir.disciplines.structure.extractors.column_projection import (
                project_column_candidates,
                summarize_column_projection,
            )

            by_drawing = grouped.get(extractor_id) or {}
            rows = []
            projected_all: list[dict[str, Any]] = []
            for drawing in sorted(by_drawing):
                projected = project_column_candidates(by_drawing[drawing])
                projected_all.extend(projected)
                revision = ""
                if projected:
                    cid = str(projected[0].get("candidate_group_id") or "")
                    parts = cid.split(":")
                    if len(parts) >= 2:
                        revision = parts[1]
                row = {"drawing_number": drawing, "candidates": projected}
                rows.append(
                    stamp_page_contract(
                        row,
                        drawing_number=drawing,
                        revision_key=revision or "unknown",
                        members=projected,
                        schema_id="cdm.column_object_projection_page/1.0.0",
                    )
                )
            folder.mkdir(parents=True, exist_ok=True)
            jsonl_path = folder / "observations.jsonl"
            _write_jsonl(jsonl_path, rows)
            summary = summarize_column_projection(projected_all)
            write_artifact_manifest(
                folder / "manifest.json",
                extractor_id=extractor_id,
                schema_ids=[
                    "cdm.identity_candidate/1.0.0",
                    "cdm.column_object_projection/1.0.0",
                    "cdm.column_object_projection_page/1.0.0",
                ],
                artifact_path=jsonl_path,
                consumed=consumed,
                extra={"id": extractor_id, "status": "projected", **summary},
                role="projection",
                projects_from=str(groups_path),
                source_content_hash=groups_hash,
            )
            counts[extractor_id] = int(summary.get("record_count") or 0)
            continue
        by_drawing = grouped.get(extractor_id) or {}
        rows = []
        for drawing in sorted(by_drawing):
            enriched: list[dict[str, Any]] = []
            for item in by_drawing[drawing]:
                rec = dict(item)
                rec = enrich_identity_record(rec)
                enriched.append(rec)
            candidates = enriched
            revision = ""
            if candidates:
                cid = str(candidates[0].get("candidate_group_id") or "")
                parts = cid.split(":")
                if len(parts) >= 2:
                    revision = parts[1]
            row = {
                "drawing_number": drawing,
                "candidates": candidates,
            }
            rows.append(
                stamp_page_contract(
                    row,
                    drawing_number=drawing,
                    revision_key=revision or "unknown",
                    members=candidates,
                    schema_id="cdm.identity_candidate/1.0.0",
                )
            )
        folder.mkdir(parents=True, exist_ok=True)
        jsonl_path = folder / "observations.jsonl"
        _write_jsonl(jsonl_path, rows)
        total = sum(len(item["candidates"]) for item in rows)
        write_artifact_manifest(
            folder / "manifest.json",
            extractor_id=extractor_id,
            schema_ids=["cdm.identity_candidate/1.0.0"],
            artifact_path=jsonl_path,
            consumed=consumed,
            extra={
                "id": extractor_id,
                "status": "projected",
                "record_count": total,
                "drawing_count": len(rows),
            },
            role="projection",
            projects_from=str(groups_path),
            source_content_hash=groups_hash,
        )
        counts[extractor_id] = total
    return counts


def write_extractor_projection(destination: str | Path, extractor_id: str) -> dict[str, Any]:
    """独立 ``--only <extractor_id>``：从已有 L3 产物投影。"""

    root = Path(destination)
    if extractor_id in STRUCTURE_SPECIALIST_EXTRACTOR_IDS:
        from cdm_ir.disciplines.structure.extractors.specialist_projection import (
            run_project_specialist_projection,
        )

        return run_project_specialist_projection(root, extractor_id)
    spatial = root / "spatial-observations"
    if extractor_id == "storey_height":
        path = spatial / "storey_height_schedule.json"
        payload = _read_json(path)
        project_candidates_by_extractor(root, (), storey_schedule=payload)
        return {"id": extractor_id, "status": "projected", "source": str(path)}
    if extractor_id == "level_elevation":
        path = spatial / "level_elevation_resolution.json"
        payload = _read_json(path)
        project_candidates_by_extractor(root, (), level_resolution=payload)
        return {"id": extractor_id, "status": "projected", "source": str(path)}
    if extractor_id == "vertical_system":
        from cdm_ir.extractors.common.vertical_system import run_project_vertical_system

        return run_project_vertical_system(root)
    if extractor_id == "index_bubble":
        from cdm_ir.extractors.common.index_bubble import run_project_index_bubble

        groups = _read_jsonl(spatial / "candidate_groups.jsonl")
        presenter = try_open_presenter(root)
        circles = _presenter_circle_by_handle(presenter)
        by_drawing: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
        for record in groups:
            if str(record.get("candidate_kind") or "") == "index_bubble":
                drawing = _drawing_of(record)
                if drawing:
                    by_drawing[drawing].append(
                        _fill_index_bubble_geometry(dict(record), circles)
                    )
        return run_project_index_bubble(root, by_drawing)
    if extractor_id == "index_crossref":
        from cdm_ir.extractors.common.index_crossref import run_project_index_crossref

        return run_project_index_crossref(root)
    if extractor_id == "legend":
        from cdm_ir.extractors.common.legend import run_project_legend

        return run_project_legend(root)
    groups_path = spatial / "candidate_groups.jsonl"
    groups = _read_jsonl(groups_path)
    counts = project_candidates_by_extractor(root, groups, only_ids=(extractor_id,))
    return {
        "id": extractor_id,
        "status": "projected",
        "record_count": counts.get(extractor_id, 0),
        "source": str(groups_path),
    }


def _read_json(path: Path) -> dict[str, Any]:
    import json

    if not path.is_file():
        raise FileNotFoundError(f"缺少提取产物: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    import json

    if not path.is_file():
        raise FileNotFoundError(f"缺少提取产物: {path}")
    rows: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            text = line.strip()
            if text:
                rows.append(json.loads(text))
    return rows


def _write_json(path: Path, payload: Mapping[str, Any]) -> None:
    import json

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _write_jsonl(path: Path, rows: Iterable[Mapping[str, Any]]) -> None:
    import json

    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")


# Re-export helpers the pipeline uses without importing this module's graph twice.
__all__ = [
    "EXTRACTORS",
    "ExtractorManifest",
    "ExtractorRegistryError",
    "IdentityRun",
    "active_extractors",
    "all_extractor_ids",
    "embedded_pipeline_manifests",
    "get_manifest",
    "has_identity_extractors",
    "identity_extractors",
    "identity_runs_for",
    "is_frozen_extractor",
    "known_consume_keys",
    "overlay_fallback_ids",
    "pipeline_code_paths",
    "project_candidates_by_extractor",
    "topological_order",
    "unknown_consumes",
    "unknown_consumes_for",
    "validate_registry",
    "write_extractor_projection",
]
