"""Load formal CDM project artifacts and publish complete 3D_Shower scenes.

All joins are ID equality joins.  This module never searches by distance,
drawing-title tokens, layer names, marks, or approximate geometry.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Iterable, Mapping, Sequence

from cdm_ir.preview.shower3d import shower_3d_dir
from cdm_ir.preview.shower3d_adapters import (
    AdapterInput,
    AdaptationResult,
    AdapterRegistry,
    adapt_inputs,
    default_registry,
)
from cdm_ir.preview.shower3d_scene import (
    ELEVATION_DIMENSION_KINDS,
    OmissionRecord,
    SceneBundle,
    SceneObject,
    ScenePackage,
    SceneRequest,
    build_scene,
    write_scene_to_outputs,
)
from cdm_ir.preview.shower3d_scope import compose_scene_scope
from cdm_ir.preview.shower3d_web import Shower3DWebPackage, build_shower3d_web


SOLIDS_REL = Path("components") / "solid_objects" / "observations.jsonl"
CANDIDATES_REL = Path("spatial-observations") / "candidate_groups.jsonl"
OBJECTS_REL = Path("building-model") / "building_objects.jsonl"
BINDINGS_REL = Path("building-model") / "object_bindings.jsonl"
RELATIONS_REL = Path("building-model") / "building_relations.jsonl"
VERTICAL_REL = Path("components") / "vertical_system" / "observations.json"
OPENING_HEIGHT_REL = Path("components") / "opening_height" / "observations.jsonl"
OPENING_STYLE_REL = Path("components") / "door_window_styler" / "observations.jsonl"

LOCAL_FAMILY_DIMENSIONS = MappingProxyType(
    {
        "wall_leaf": frozenset(
            {"length", "thickness", "height", "bottom_elevation", "top_elevation"}
        ),
        "door_void": frozenset(
            {
                "width",
                "height",
                "sill_height",
                "bottom_elevation",
                "top_elevation",
                "host_wall_thickness",
            }
        ),
        "window_void": frozenset(
            {
                "width",
                "height",
                "sill_height",
                "bottom_elevation",
                "top_elevation",
                "host_wall_thickness",
            }
        ),
        "beam": frozenset(
            {
                "axis_length",
                "section_width",
                "section_depth",
                "bottom_elevation",
                "top_elevation",
            }
        ),
        "column": frozenset(
            {
                "section_width",
                "section_depth",
                "segment_height",
                "bottom_elevation",
                "top_elevation",
            }
        ),
        "slab": frozenset(
            {
                "overall_span_x",
                "overall_span_y",
                "thickness",
                "bottom_elevation",
                "top_elevation",
            }
        ),
    }
)
_FIELD_EVIDENCE_PREFIXES = ("source-record:", "occurrence:", "storey:")

OBJECT_ID_KEYS = (
    "object_id",
    "wall_run_id",
    "opening_instance_id",
    "door_instance_id",
    "window_instance_id",
    "opening_type_id",
    "door_type_id",
    "window_type_id",
    "beam_instance_id",
    "beam_design_segment_id",
    "beam_type_id",
    "slab_instance_id",
    "slab_type_id",
    "column_run_id",
    "column_design_segment_id",
    "column_type_id",
)


class ProjectLoadError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class ProjectSceneInputs:
    project_ref: str
    project_root: Path
    adapter_inputs: tuple[AdapterInput, ...]
    omissions: tuple[OmissionRecord, ...]
    storey_order: tuple[str, ...]
    storey_z_ranges: Mapping[str, tuple[float, float]]
    input_stamps: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class Shower3DBuildResult:
    bundle: SceneBundle
    scene_package: ScenePackage
    web_package: Shower3DWebPackage | None
    adaptation: AdaptationResult


def load_project_scene_inputs(
    project_root: str | Path,
    *,
    project_ref: str | None = None,
    request: SceneRequest | None = None,
) -> ProjectSceneInputs:
    root = Path(project_root).expanduser().resolve()
    if not root.is_dir():
        raise ProjectLoadError(f"project root does not exist: {root}")
    ref = str(project_ref or root.name).strip()
    if not ref:
        raise ProjectLoadError(f"project_ref is empty for {root}")

    solids_path = root / SOLIDS_REL
    if not solids_path.is_file():
        raise ProjectLoadError(f"missing formal solid_objects: {solids_path}")
    solids = tuple(_read_jsonl(solids_path))
    if not solids:
        raise ProjectLoadError(f"formal solid_objects is empty: {solids_path}")

    omissions: list[OmissionRecord] = []
    candidates = _read_optional_jsonl(root / CANDIDATES_REL, ref, omissions, "candidate_groups_missing")
    building_objects = _read_optional_jsonl(root / OBJECTS_REL, ref, omissions, "building_objects_missing")
    object_bindings = _read_optional_jsonl(root / BINDINGS_REL, ref, omissions, "object_bindings_missing")
    relations = tuple(_read_jsonl(root / RELATIONS_REL)) if (root / RELATIONS_REL).is_file() else ()
    opening_heights = (
        tuple(_read_jsonl(root / OPENING_HEIGHT_REL))
        if (root / OPENING_HEIGHT_REL).is_file()
        else ()
    )
    opening_styles = (
        tuple(_read_jsonl(root / OPENING_STYLE_REL))
        if (root / OPENING_STYLE_REL).is_file()
        else ()
    )

    vertical_path = root / VERTICAL_REL
    if vertical_path.is_file():
        vertical = _read_json(vertical_path)
    else:
        vertical = None
        omissions.append(
            OmissionRecord(
                reason="vertical_system_missing",
                project_ref=ref,
                detail=f"missing {VERTICAL_REL.as_posix()}",
            )
        )

    candidate_index, conflicted_candidates = _exact_index(candidates, "candidate_group_id")
    object_index = _building_object_index(building_objects)
    relation_out = _relations_by_source(relations)
    storey_order = _storey_order(vertical)
    storey_z_ranges = _storey_z_ranges(vertical)
    display_clip, clip_omission = _display_clip(request, ref, vertical, storey_order)
    if clip_omission is not None:
        omissions.append(clip_omission)

    solid_index, conflicted_solids = _exact_index(solids, "solid_id")
    for solid_id in sorted(conflicted_solids):
        omissions.append(
            OmissionRecord(
                reason="solid_id_conflict",
                project_ref=ref,
                namespace="solid_id",
                object_ref=solid_id,
                detail="several solid rows with different content share this solid_id; none is bound",
            )
        )
    inputs: list[AdapterInput] = []
    seen_solids: set[str] = set()
    for solid in solids:
        solid_id = str(solid.get("solid_id") or "").strip()
        if not solid_id:
            omissions.append(
                OmissionRecord(
                    reason="solid_id_missing",
                    project_ref=ref,
                    detail="solid row has no exact solid_id",
                )
            )
            continue
        if solid_id in seen_solids or solid_id not in solid_index:
            continue
        seen_solids.add(solid_id)
        candidate_ids = _solid_candidate_ids(solid)
        conflicted = sorted(set(candidate_ids) & conflicted_candidates)
        if conflicted:
            omissions.append(
                OmissionRecord(
                    reason="candidate_group_id_conflict",
                    project_ref=ref,
                    namespace="solid_id",
                    object_ref=solid_id,
                    detail="candidate rows with different content share "
                    + ", ".join(conflicted)
                    + "; the solid is not bound",
                )
            )
            continue
        candidate = _primary_candidate(solid, candidate_ids, candidate_index)
        if candidate is None:
            omissions.append(
                OmissionRecord(
                    reason="candidate_not_found",
                    project_ref=ref,
                    namespace="solid_id",
                    object_ref=solid_id,
                    detail="solid candidate_group_id(s) have no exact candidate record",
                )
            )
        selected_bindings, selected_objects = _exact_object_closure(
            solid=solid,
            candidate_ids=candidate_ids,
            object_bindings=object_bindings,
            object_index=object_index,
            relations_by_source=relation_out,
        )
        extras: list[Mapping[str, Any]] = list(selected_bindings)
        extras.extend(
            item
            for item in opening_heights
            if str(item.get("candidate_group_id") or "") in set(candidate_ids)
        )
        # Style payloads may contain a nested styles array.  The adapter performs
        # an exact mark lookup only after the fill object was joined by ID.
        extras.extend(opening_styles)
        inputs.append(
            AdapterInput(
                project_ref=ref,
                solid=solid,
                candidate=candidate,
                building_objects=selected_objects,
                bindings=tuple(extras),
                vertical_system=vertical,
                request=request,
                display_clip_z_range_m=display_clip,
            )
        )

    if not inputs:
        raise ProjectLoadError(f"no addressable solid rows in {solids_path}")
    stamps = _input_stamps(root)
    return ProjectSceneInputs(
        project_ref=ref,
        project_root=root,
        adapter_inputs=tuple(inputs),
        omissions=tuple(omissions),
        storey_order=storey_order,
        storey_z_ranges=storey_z_ranges,
        input_stamps=stamps,
    )


def build_projects_scene(
    *,
    project_roots: Sequence[str | Path],
    request: SceneRequest,
    outputs_root: str | Path,
    registry: AdapterRegistry | None = None,
    generated_at: str | None = None,
    allow_empty: bool = False,
    emit_shards: bool = False,
    emit_local_scenes: bool = False,
    sample_clips: Sequence[Mapping[str, Any]] = (),
    required_families: Sequence[str] = (),
) -> Shower3DBuildResult:
    roots = tuple(Path(item).expanduser().resolve() for item in project_roots)
    if not roots:
        raise ProjectLoadError("at least one project root is required")
    refs = tuple(root.name for root in roots)
    if len(set(refs)) != len(refs):
        raise ProjectLoadError("project root basenames must be unique")
    if tuple(sorted(refs)) != request.project_refs:
        raise ProjectLoadError(
            f"request project_refs {request.project_refs} do not match roots {tuple(sorted(refs))}"
        )
    if emit_shards:
        return _build_project_shards(
            roots=roots,
            request=request,
            outputs_root=outputs_root,
            registry=registry,
            generated_at=generated_at,
            emit_local_scenes=emit_local_scenes,
            sample_clips=sample_clips,
            required_families=required_families,
        )
    result = _build_one_project_scene(
        roots=roots,
        request=request,
        outputs_root=outputs_root,
        registry=registry,
        generated_at=generated_at,
        allow_empty=allow_empty,
        index_web=not emit_local_scenes,
    )
    if emit_local_scenes:
        _emit_local_and_clip_scenes(
            roots=roots,
            project_refs=request.project_refs,
            outputs_root=outputs_root,
            registry=registry,
            generated_at=generated_at,
            objects=result.adaptation.objects,
            sample_clips=sample_clips,
            required_families=required_families,
        )
        web_package = build_shower3d_web(
            shower_3d_dir(outputs_root),
            default_scene_id=result.bundle.scene_id,
            generated_at=generated_at,
        )
        return Shower3DBuildResult(
            bundle=result.bundle,
            scene_package=result.scene_package,
            web_package=web_package,
            adaptation=result.adaptation,
        )
    return result


def _build_one_project_scene(
    *,
    roots: Sequence[Path],
    request: SceneRequest,
    outputs_root: str | Path,
    registry: AdapterRegistry | None,
    generated_at: str | None,
    allow_empty: bool,
    index_web: bool,
    default_scene_id: str | None = None,
    facet_storeys: Sequence[str] | None = None,
    facet_disciplines: Sequence[str] | None = None,
) -> Shower3DBuildResult:
    projects = tuple(
        load_project_scene_inputs(root, project_ref=root.name, request=request)
        for root in roots
    )
    all_inputs = tuple(item for project in projects for item in project.adapter_inputs)
    active_registry = registry or default_registry()
    adaptation = adapt_inputs(all_inputs, registry=active_registry)
    inherited = tuple(
        item for project in projects for item in project.omissions
    ) + adaptation.omissions
    if not adaptation.objects:
        reasons = sorted({item.reason for item in inherited})
        raise ProjectLoadError(
            "no SceneObject was produced from formal solids; "
            f"omission reasons={reasons or ['none']}"
        )
    bundle = build_scene(
        request,
        adaptation.objects,
        storey_orders={project.project_ref: project.storey_order for project in projects},
        storey_z_ranges={
            project.project_ref: project.storey_z_ranges for project in projects
        },
        inherited_omissions=inherited,
    )
    if not bundle.objects and not allow_empty:
        reasons = sorted({item.reason for item in bundle.omissions})
        raise ProjectLoadError(
            "scene selection resolved to zero exact objects; "
            f"omission reasons={reasons or ['none']}"
        )
    combined_stamps = {
        project.project_ref: project.input_stamps for project in projects
    }
    scene_package = write_scene_to_outputs(
        bundle,
        outputs_root,
        input_stamps=combined_stamps,
        generated_at=generated_at,
    )
    web_package = None
    if index_web:
        web_package = build_shower3d_web(
            shower_3d_dir(outputs_root),
            default_scene_id=default_scene_id or bundle.scene_id,
            generated_at=generated_at,
            facet_storeys=facet_storeys,
            facet_disciplines=facet_disciplines,
        )
    return Shower3DBuildResult(
        bundle=bundle,
        scene_package=scene_package,
        web_package=web_package,
        adaptation=adaptation,
    )


def _build_project_shards(
    *,
    roots: Sequence[Path],
    request: SceneRequest,
    outputs_root: str | Path,
    registry: AdapterRegistry | None,
    generated_at: str | None,
    emit_local_scenes: bool = False,
    sample_clips: Sequence[Mapping[str, Any]] = (),
    required_families: Sequence[str] = (),
) -> Shower3DBuildResult:
    discovery = SceneRequest(project_refs=request.project_refs, scope="project")
    _reset_published_scenes(outputs_root)
    seed = _build_one_project_scene(
        roots=roots,
        request=discovery,
        outputs_root=outputs_root,
        registry=registry,
        generated_at=generated_at,
        allow_empty=True,
        index_web=False,
    )
    appeared = tuple(sorted({item.discipline for item in seed.adaptation.objects}))
    discovery_projects = tuple(
        load_project_scene_inputs(root, project_ref=root.name, request=discovery)
        for root in roots
    )
    storeys = _union_storey_orders(discovery_projects)
    shard_requests = _shard_requests(
        project_refs=request.project_refs,
        disciplines=appeared,
        storeys=storeys,
    )
    project_result = seed
    for shard_request in shard_requests:
        if shard_request.scope_kind == "project":
            continue
        if not _seed_covers_shard(seed.adaptation.objects, shard_request):
            continue
        _build_one_project_scene(
            roots=roots,
            request=shard_request,
            outputs_root=outputs_root,
            registry=registry,
            generated_at=generated_at,
            allow_empty=True,
            index_web=False,
        )
    if emit_local_scenes:
        _emit_local_and_clip_scenes(
            roots=roots,
            project_refs=request.project_refs,
            outputs_root=outputs_root,
            registry=registry,
            generated_at=generated_at,
            objects=seed.adaptation.objects,
            sample_clips=sample_clips,
            required_families=required_families,
        )
    web_package = build_shower3d_web(
        shower_3d_dir(outputs_root),
        default_scene_id=project_result.bundle.scene_id,
        generated_at=generated_at,
        facet_storeys=storeys,
        facet_disciplines=appeared,
    )
    return Shower3DBuildResult(
        bundle=project_result.bundle,
        scene_package=project_result.scene_package,
        web_package=web_package,
        adaptation=project_result.adaptation,
    )


def _reset_published_scenes(outputs_root: str | Path) -> None:
    """Drop leftover shards so empty combos from a previous build do not linger."""

    scenes = shower_3d_dir(outputs_root) / "scenes"
    if scenes.is_dir():
        shutil.rmtree(scenes)


def _seed_covers_shard(objects: Sequence[Any], request: SceneRequest) -> bool:
    """Skip empty discipline/storey shards instead of publishing a blank card."""

    wanted_disciplines = set(request.disciplines or ())
    wanted_storeys = set(request.storey_refs() or ())
    for item in objects:
        if wanted_disciplines and getattr(item, "discipline", None) not in wanted_disciplines:
            continue
        refs = set(getattr(item, "storey_refs", ()) or ())
        if wanted_storeys and refs.isdisjoint(wanted_storeys):
            continue
        return True
    return False


def _shard_requests(
    *,
    project_refs: tuple[str, ...],
    disciplines: Sequence[str],
    storeys: Sequence[str],
) -> tuple[SceneRequest, ...]:
    requests = [SceneRequest(project_refs=project_refs, scope="project")]
    for discipline in disciplines:
        requests.append(
            SceneRequest(
                project_refs=project_refs,
                scope=compose_scene_scope("discipline", discipline=discipline),
            )
        )
    for storey_ref in storeys:
        requests.append(
            SceneRequest(
                project_refs=project_refs,
                scope=compose_scene_scope("storey", storey_ref=storey_ref),
            )
        )
    for discipline in disciplines:
        for storey_ref in storeys:
            requests.append(
                SceneRequest(
                    project_refs=project_refs,
                    scope=compose_scene_scope(
                        "discipline_storey",
                        discipline=discipline,
                        storey_ref=storey_ref,
                    ),
                )
            )
    return tuple(requests)


def _emit_local_and_clip_scenes(
    *,
    roots: Sequence[Path],
    project_refs: tuple[str, ...],
    outputs_root: str | Path,
    registry: AdapterRegistry | None,
    generated_at: str | None,
    objects: Sequence[SceneObject],
    sample_clips: Sequence[Mapping[str, Any]],
    required_families: Sequence[str],
) -> None:
    families = tuple(required_families) or tuple(LOCAL_FAMILY_DIMENSIONS)
    for _solid_type, item in _pick_complete_locals(objects, families).items():
        _build_one_project_scene(
            roots=roots,
            request=SceneRequest(
                project_refs=project_refs,
                scope="objects",
                solid_ids=(item.solid_id,),
            ),
            outputs_root=outputs_root,
            registry=registry,
            generated_at=generated_at,
            allow_empty=False,
            index_web=False,
        )
    for spec in sample_clips:
        if not isinstance(spec, Mapping):
            continue
        target = _pick_clip_target(objects, spec)
        from_ref, to_ref = _clip_endpoints(spec)
        if target is None or not from_ref or not to_ref:
            continue
        _build_one_project_scene(
            roots=roots,
            request=SceneRequest(
                project_refs=project_refs,
                scope="objects",
                solid_ids=(target.solid_id,),
                storey_from_ref=from_ref,
                storey_to_ref=to_ref,
            ),
            outputs_root=outputs_root,
            registry=registry,
            generated_at=generated_at,
            allow_empty=False,
            index_web=False,
        )


def _pick_complete_locals(
    objects: Sequence[SceneObject],
    families: Sequence[str],
) -> dict[str, SceneObject]:
    wanted = {str(item) for item in families if str(item) in LOCAL_FAMILY_DIMENSIONS}
    chosen: dict[str, SceneObject] = {}
    for item in sorted(objects, key=lambda row: (row.solid_type, row.project_ref, row.solid_id)):
        if item.solid_type not in wanted or item.solid_type in chosen:
            continue
        if _local_scene_complete(item):
            chosen[item.solid_type] = item
    return chosen


def _pick_clip_target(
    objects: Sequence[SceneObject],
    spec: Mapping[str, Any],
) -> SceneObject | None:
    solid_type = str(spec.get("solid_type") or "").strip()
    discipline = str(spec.get("discipline") or "").strip()
    matches = [
        item
        for item in objects
        if (not solid_type or item.solid_type == solid_type)
        and (not discipline or item.discipline == discipline)
        and item.z_bottom_m is not None
        and item.z_top_m is not None
        and _local_scene_complete(item)
    ]
    matches.sort(
        key=lambda item: (
            0 if len(item.storey_refs) > 1 else 1,
            item.project_ref,
            item.solid_id,
        )
    )
    return matches[0] if matches else None


def _clip_endpoints(spec: Mapping[str, Any]) -> tuple[str, str]:
    from_ref = str(spec.get("from_ref") or "").strip()
    raw = spec.get("to_ref")
    if isinstance(raw, (list, tuple)):
        to_ref = str(raw[-1] or "").strip() if raw else ""
    else:
        to_ref = str(raw or "").strip()
    return from_ref, to_ref


def _local_scene_complete(item: SceneObject) -> bool:
    required = LOCAL_FAMILY_DIMENSIONS.get(item.solid_type)
    if not required:
        return False
    if not (
        item.solid_id
        and item.candidate_group_ids
        and item.building_object_ids
        and item.evidence_refs
    ):
        return False
    dimensions = {row.kind: row for row in item.dimensions}
    if not required <= set(dimensions):
        return False
    for kind in required:
        row = dimensions[kind]
        if row.value is None or not row.unit or not row.derivation:
            return False
        need = 1 if kind in ELEVATION_DIMENSION_KINDS else 2
        if len(row.anchors or ()) < need:
            return False
        if not any(
            str(ref).startswith(_FIELD_EVIDENCE_PREFIXES) for ref in row.evidence_refs
        ):
            return False
    return True


def _union_storey_orders(projects: Sequence[ProjectSceneInputs]) -> tuple[str, ...]:
    seen: list[str] = []
    for project in projects:
        for storey_ref in project.storey_order:
            if storey_ref not in seen:
                seen.append(storey_ref)
    return tuple(seen)


def _read_optional_jsonl(
    path: Path,
    project_ref: str,
    omissions: list[OmissionRecord],
    reason: str,
) -> tuple[dict[str, Any], ...]:
    if path.is_file():
        return tuple(_read_jsonl(path))
    omissions.append(
        OmissionRecord(
            reason=reason,
            project_ref=project_ref,
            detail=f"missing required join input {path.name}",
        )
    )
    return ()


def _read_jsonl(path: Path) -> Iterable[dict[str, Any]]:
    try:
        handle = path.open(encoding="utf-8")
    except OSError as error:
        raise ProjectLoadError(f"cannot read {path}: {error}") from error
    with handle:
        for line_number, line in enumerate(handle, 1):
            text = line.strip()
            if not text:
                continue
            try:
                row = json.loads(text)
            except json.JSONDecodeError as error:
                raise ProjectLoadError(f"invalid JSONL {path}:{line_number}: {error}") from error
            if not isinstance(row, dict):
                raise ProjectLoadError(f"JSONL row is not an object: {path}:{line_number}")
            yield row


def _read_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ProjectLoadError(f"cannot read JSON {path}: {error}") from error
    if not isinstance(payload, dict):
        raise ProjectLoadError(f"JSON root is not an object: {path}")
    return payload


def _exact_index(
    rows: Sequence[Mapping[str, Any]], key: str
) -> tuple[dict[str, Mapping[str, Any]], frozenset[str]]:
    """Rows by ``key``.  Repeats of an identical row are one row; an id carried by rows that
    differ is ambiguous, so it is left out of the index and returned as conflicted."""

    result: dict[str, Mapping[str, Any]] = {}
    conflicted: set[str] = set()
    for row in rows:
        token = str(row.get(key) or "").strip()
        if not token:
            continue
        previous = result.get(token)
        if previous is None:
            result[token] = row
        elif _canonical_row(previous) != _canonical_row(row):
            conflicted.add(token)
    for token in conflicted:
        del result[token]
    return result, frozenset(conflicted)


def _canonical_row(row: Mapping[str, Any]) -> str:
    return json.dumps(row, ensure_ascii=False, sort_keys=True)


def _building_object_index(
    rows: Sequence[Mapping[str, Any]],
) -> dict[str, Mapping[str, Any]]:
    result: dict[str, Mapping[str, Any]] = {}
    for row in rows:
        ids = _object_ids(row)
        for token in ids:
            previous = result.get(token)
            if previous is not None and previous is not row:
                raise ProjectLoadError(f"duplicate building object id: {token}")
            result[token] = row
    return result


def _object_ids(row: Mapping[str, Any]) -> tuple[str, ...]:
    return tuple(
        sorted(
            {
                str(row.get(key)).strip()
                for key in OBJECT_ID_KEYS
                if str(row.get(key) or "").strip()
            }
        )
    )


def _solid_candidate_ids(solid: Mapping[str, Any]) -> tuple[str, ...]:
    values = [solid.get("candidate_group_id")]
    values.extend(solid.get("candidate_group_ids") or ())
    return tuple(sorted({str(item).strip() for item in values if str(item or "").strip()}))


def _primary_candidate(
    solid: Mapping[str, Any],
    candidate_ids: Sequence[str],
    index: Mapping[str, Mapping[str, Any]],
) -> Mapping[str, Any] | None:
    primary = str(solid.get("candidate_group_id") or "").strip()
    if primary:
        return index.get(primary)
    matches = [index[item] for item in candidate_ids if item in index]
    return matches[0] if len(matches) == 1 else None


def _exact_object_closure(
    *,
    solid: Mapping[str, Any],
    candidate_ids: Sequence[str],
    object_bindings: Sequence[Mapping[str, Any]],
    object_index: Mapping[str, Mapping[str, Any]],
    relations_by_source: Mapping[str, Sequence[Mapping[str, Any]]],
) -> tuple[tuple[Mapping[str, Any], ...], tuple[Mapping[str, Any], ...]]:
    candidate_set = set(candidate_ids)
    selected_bindings = [
        row
        for row in object_bindings
        if str(row.get("candidate_group_ref") or row.get("candidate_group_id") or "")
        in candidate_set
    ]
    object_ids: set[str] = set()
    for value in (solid.get("building_object_ref"), *(solid.get("building_object_refs") or ())):
        token = str(value or "").strip()
        if token in object_index:
            object_ids.add(token)
    for row in selected_bindings:
        object_ids.update(_record_object_refs(row, object_index))
    for token, row in object_index.items():
        if str(row.get("candidate_group_ref") or "") in candidate_set:
            object_ids.add(token)

    queue = list(sorted(object_ids))
    selected_relations: list[Mapping[str, Any]] = []
    seen_relations: set[str] = set()
    while queue:
        object_id = queue.pop(0)
        row = object_index.get(object_id)
        if row is not None:
            for ref in _record_object_refs(row, object_index):
                if ref not in object_ids:
                    object_ids.add(ref)
                    queue.append(ref)
        for relation in relations_by_source.get(object_id, ()):
            relation_key = json.dumps(relation, ensure_ascii=False, sort_keys=True)
            if relation_key not in seen_relations:
                seen_relations.add(relation_key)
                selected_relations.append(relation)
            target = str(relation.get("target_ref") or "").strip()
            if target in object_index and target not in object_ids:
                object_ids.add(target)
                queue.append(target)

    unique_objects = {
        id(object_index[token]): object_index[token]
        for token in object_ids
        if token in object_index
    }
    objects = tuple(
        sorted(
            unique_objects.values(),
            key=lambda item: (_object_ids(item) or ("",))[0],
        )
    )
    bindings = tuple(
        sorted(
            (*selected_bindings, *selected_relations),
            key=lambda item: json.dumps(item, ensure_ascii=False, sort_keys=True),
        )
    )
    return bindings, objects


# L6 Door/WindowInstance bind the host as ``hosted_by``, not ``host_wall_ref``.
# Exact ID join only; never nearest-wall search.
_OBJECT_REF_ALIAS_KEYS = frozenset({"hosted_by"})


def _record_object_refs(
    row: Mapping[str, Any], object_index: Mapping[str, Mapping[str, Any]]
) -> set[str]:
    found: set[str] = set()
    for key, value in row.items():
        if key.endswith("_ref") or key in _OBJECT_REF_ALIAS_KEYS:
            token = str(value or "").strip()
            if token in object_index:
                found.add(token)
        elif key.endswith("_refs") and isinstance(value, (list, tuple)):
            found.update(str(item) for item in value if str(item) in object_index)
    return found


def _relations_by_source(
    relations: Sequence[Mapping[str, Any]],
) -> dict[str, tuple[Mapping[str, Any], ...]]:
    found: dict[str, list[Mapping[str, Any]]] = {}
    for row in relations:
        source = str(row.get("source_ref") or "").strip()
        target = str(row.get("target_ref") or "").strip()
        if source and target:
            found.setdefault(source, []).append(row)
    return {
        key: tuple(
            sorted(value, key=lambda item: json.dumps(item, ensure_ascii=False, sort_keys=True))
        )
        for key, value in found.items()
    }


def _storey_z_ranges(
    vertical: Mapping[str, Any] | None,
) -> dict[str, tuple[float, float]]:
    if not isinstance(vertical, Mapping):
        return {}
    result: dict[str, tuple[float, float]] = {}
    for item in vertical.get("storeys") or ():
        if not isinstance(item, Mapping):
            continue
        storey_id = str(item.get("storey_id") or "").strip()
        raw = item.get("z_range")
        if not storey_id or not isinstance(raw, (list, tuple)) or len(raw) < 2:
            continue
        low, high = raw[0], raw[1]
        if (
            isinstance(low, bool)
            or isinstance(high, bool)
            or not isinstance(low, (int, float))
            or not isinstance(high, (int, float))
            or float(high) <= float(low)
        ):
            continue
        result[storey_id] = (float(low), float(high))
    return result


def _storey_order(vertical: Mapping[str, Any] | None) -> tuple[str, ...]:
    if not isinstance(vertical, Mapping):
        return ()
    order = tuple(
        str(item.get("storey_id") or "").strip()
        for item in vertical.get("storeys") or ()
        if isinstance(item, Mapping) and str(item.get("storey_id") or "").strip()
    )
    if len(set(order)) != len(order):
        raise ProjectLoadError("vertical_system has duplicate storey_id rows")
    return order


def _display_clip(
    request: SceneRequest | None,
    project_ref: str,
    vertical: Mapping[str, Any] | None,
    storey_order: Sequence[str],
) -> tuple[tuple[float, float] | None, OmissionRecord | None]:
    if request is None or not request.storey_from_ref or not request.storey_to_ref:
        return None, None
    if not isinstance(vertical, Mapping) or not storey_order:
        return None, OmissionRecord(
            reason="display_clip_unresolved",
            project_ref=project_ref,
            detail="storey range requested but vertical_system is unavailable",
        )
    try:
        start = tuple(storey_order).index(request.storey_from_ref)
        end = tuple(storey_order).index(request.storey_to_ref)
    except ValueError:
        return None, OmissionRecord(
            reason="display_clip_unresolved",
            project_ref=project_ref,
            detail="requested exact storey_ref is absent from vertical_system",
        )
    if start > end:
        return None, OmissionRecord(
            reason="display_clip_unresolved",
            project_ref=project_ref,
            detail="requested storey range is reversed",
        )
    by_ref = {
        str(item.get("storey_id") or ""): item
        for item in vertical.get("storeys") or ()
        if isinstance(item, Mapping)
    }
    lows: list[float] = []
    highs: list[float] = []
    for storey_ref in tuple(storey_order)[start : end + 1]:
        raw = (by_ref.get(storey_ref) or {}).get("z_range")
        if not isinstance(raw, (list, tuple)) or len(raw) < 2:
            continue
        low, high = raw[0], raw[1]
        if (
            isinstance(low, bool)
            or isinstance(high, bool)
            or not isinstance(low, (int, float))
            or not isinstance(high, (int, float))
            or float(high) <= float(low)
        ):
            # Named storey without height (e.g. storey:roof) stays unresolved.
            # Do not invent a top; clip to the evidenced subset of the range.
            continue
        lows.append(float(low))
        highs.append(float(high))
    if not lows:
        return None, OmissionRecord(
            reason="display_clip_unresolved",
            project_ref=project_ref,
            detail="requested storey range has no evidenced z_range",
        )
    return (min(lows), max(highs)), None


def _input_stamps(root: Path) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for relative in (
        SOLIDS_REL,
        CANDIDATES_REL,
        OBJECTS_REL,
        BINDINGS_REL,
        RELATIONS_REL,
        VERTICAL_REL,
        OPENING_HEIGHT_REL,
        OPENING_STYLE_REL,
    ):
        path = root / relative
        if not path.is_file():
            continue
        result[relative.as_posix()] = {
            "size": path.stat().st_size,
            "sha256": _sha256(path),
        }
    return result


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


__all__ = [
    "BINDINGS_REL",
    "CANDIDATES_REL",
    "OBJECTS_REL",
    "ProjectLoadError",
    "ProjectSceneInputs",
    "SOLIDS_REL",
    "Shower3DBuildResult",
    "VERTICAL_REL",
    "build_projects_scene",
    "load_project_scene_inputs",
]
