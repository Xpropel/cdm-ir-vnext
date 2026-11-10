"""战役六 6-1/6-3/6-4/6-5/6-6：从现网嵌套字段与闭集案件投影装配边。只归集，不重算绑定、不就近补边。"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from cdm_ir.assembly.view import (
    ASSEMBLY_INDEX_REL,
    EDGE_STATUSES,
    FORBIDDEN_BASIS,
    SCHEMA_ID,
    SCHEMA_VERSION,
    validate_assembly_edge,
)
from cdm_ir.evidence.compat import (
    consumed_presenter_fingerprint,
    sha256_file,
    write_artifact_manifest,
)
from cdm_ir.spatial.annotation_host_link import seated_member_hosts_hit_by_object_end
from cdm_ir.spatial.axis_geometry import apply_matrix

HARVEST_EDGE_TYPES = (
    "indicator_path",
    "mark_to_member",
    "mark_to_outline",
    "bubble_to_axis",
    "circle_to_interior_text",
    "sheet_to_storey",
    "kz_assign",
    "cross_page_same_mark",
    "dimension_to_axis",
    "dimension_to_edge",
    "bubble_to_detail",
    "member_to_storey",
    "opening_to_wall_host",
)
SHEET_STOREY_BASIS = frozenset(
    {"title_token", "plan_datum", "h_annotation", "column_ladder"}
)
MEMBER_TO_STOREY_KINDS = frozenset({"slab", "beam", "column", "wall_leaf"})
MEMBER_TO_STOREY_PRODUCER = {
    "slab": "slab_extractor",
    "beam": "beam_extractor",
    "column": "column_extractor",
    "wall_leaf": "wall_leaf_extractor",
}
LEADER_BASIS_TOKENS = ("annotation_indicator", "leader")
SLAB_MARK_BASIS = "mark_text_centered_in_closed_outline_quad"
SOURCE_PREFIXES = ("source-record:", "occurrence:", "candidate-group:")
DRAWING_RE = re.compile(r":([A-Za-z0-9]+):building(?:$|:)")
CROSSREF_BOUND_BASIS = frozenset(
    {"drawing_number_mark", "same_page_same_as", "section_title"}
)
CROSSREF_DUALS = frozenset({"two_way", "one_way"})

PROJECTS_FROM = {
    "indicator_path": "components/annotation_extractor/observations.jsonl",
    "mark_to_member": "spatial-observations/candidate_groups.jsonl",
    "mark_to_outline": "spatial-observations/candidate_groups.jsonl",
    "bubble_to_axis": "components/axis_extractor/observations.jsonl",
    "circle_to_interior_text": "components/axis_extractor/observations.jsonl",
    "sheet_to_storey": "components/vertical_system/observations.json",
    "kz_assign": "adjudication/cases/manifest.jsonl",
    "cross_page_same_mark": "adjudication/cases/manifest.jsonl",
    "dimension_to_axis": "components/dimension_extractor/observations.jsonl",
    "dimension_to_edge": "components/dimension_extractor/observations.jsonl",
    "bubble_to_detail": "components/index_crossref/observations.json",
    "member_to_storey": "spatial-observations/candidate_groups.jsonl",
    "opening_to_wall_host": "components/solid_objects/observations.jsonl",
}

MANIFEST = {
    "id": "assembly_index",
    "title": "装配层归集",
    "discipline": "common",
    "grammar_layer": "gb_linework",
    "depends_on": (
        "annotation_extractor",
        "axis_extractor",
        "vertical_system",
        "L3_L4_spatial_observations",
        "column_extractor",
        "beam_extractor",
        "llm_adjudication",
        "dimension_extractor",
        "index_crossref",
        "solid_objects",
    ),
    "consumes": (
        "annotation_extractor",
        "axis_extractor",
        "vertical_system",
        "spatial_observations",
        "column_extractor",
        "beam_extractor",
        "adjudication",
        "dimension_extractor",
        "index_crossref",
        "solid_objects",
    ),
    "emits": ("assembly_index",),
    "code_paths": (
        "cdm_ir/assembly/harvest.py",
        "cdm_ir/spatial/annotation_host_link.py",
    ),
    "overlay": None,
    "in_default_pipeline": False,
    "frozen_if_discipline": (),
    "status": "already_unit",
    "entry": "run_project_assembly_index",
    "description": "只读现网字段投影 assembly_edge；不发明绑定、不改几何。",
}


def harvest_assembly_edges(destination: str | Path) -> list[dict[str, Any]]:
    """只读现网产物，写出规范边。不改 identify_*、不就近补边。"""

    root = Path(destination).expanduser().resolve()
    revision = _revision_key(root)
    edges: list[dict[str, Any]] = []
    edges.extend(_harvest_indicator_paths(root, revision))
    edges.extend(_merge_mark_to_member(root, revision))
    edges.extend(_harvest_door_window_mark_to_member(root, revision))
    edges.extend(_harvest_slab_mark_to_outline(root, revision))
    edges.extend(_harvest_bubble_to_axis(root, revision))
    edges.extend(_harvest_circle_to_interior_text(root, revision))
    edges.extend(_harvest_sheet_to_storey(root, revision))
    edges.extend(_harvest_kz_assign(root, revision))
    edges.extend(_harvest_cross_page_same_mark(root, revision))
    edges.extend(_harvest_dimension_edges(root, revision))
    edges.extend(_harvest_bubble_to_detail(root, revision))
    edges.extend(_harvest_member_to_storey(root, revision))
    edges.extend(_harvest_opening_to_wall_host(root, revision))
    edges.sort(key=lambda row: (str(row.get("edge_type") or ""), str(row.get("edge_id") or "")))
    return edges


def run_project_assembly_index(destination: str | Path) -> dict[str, Any]:
    root = Path(destination).expanduser().resolve()
    from cdm_ir.disciplines.architecture.extractors.door import (
        write_native_mark_to_member_edges,
    )

    write_native_mark_to_member_edges(root, kind="door")
    write_native_mark_to_member_edges(root, kind="window")
    edges = harvest_assembly_edges(root)
    folder = root / ASSEMBLY_INDEX_REL
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "edges.jsonl"
    path.write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in edges),
        encoding="utf-8",
    )
    counts = _count_edges(edges)
    consumed = consumed_presenter_fingerprint(root)
    for rel in dict.fromkeys(PROJECTS_FROM.values()):
        source = root / rel
        digest = sha256_file(source)
        if digest:
            consumed[rel] = digest
    write_artifact_manifest(
        folder / "manifest.json",
        extractor_id="assembly_index",
        schema_ids=[SCHEMA_ID],
        artifact_path=path,
        consumed=consumed,
        extra={
            "id": "assembly_index",
            "status": "projected",
            "record_count": len(edges),
            "counts": counts,
        },
        role="projection",
        projects_from=";".join(dict.fromkeys(PROJECTS_FROM.values())),
        source_content_hash=sha256_file(path),
    )
    return {
        "id": "assembly_index",
        "status": "projected",
        "record_count": len(edges),
        "counts": counts,
        "source": str(path),
    }


def _harvest_indicator_paths(root: Path, revision: str) -> list[dict[str, Any]]:
    edges: list[dict[str, Any]] = []
    for page in _read_jsonl(root / "components" / "annotation_extractor" / "observations.jsonl"):
        drawing = _drawing_of(page)
        for item in page.get("annotations") or ():
            if not isinstance(item, Mapping):
                continue
            companion = item.get("companion")
            if not isinstance(companion, Mapping):
                continue
            left_source = str(item.get("source_record_id") or "").strip()
            right_source = str(companion.get("source_record_id") or "").strip()
            if not left_source or not right_source:
                continue
            edges.append(
                _edge(
                    revision=revision,
                    edge_type="indicator_path",
                    left=_endpoint(
                        "text",
                        source_record_id=left_source,
                        occurrence_id=item.get("occurrence_id"),
                        drawing_number=drawing,
                    ),
                    right=_endpoint(
                        "path",
                        source_record_id=right_source,
                        occurrence_id=companion.get("occurrence_id"),
                        drawing_number=drawing,
                    ),
                    basis="companion_path",
                    producer="annotation_extractor",
                    drawing_numbers=_drawings(drawing),
                    evidence_refs=_refs(
                        (left_source, item.get("occurrence_id"), right_source, companion.get("occurrence_id"))
                    ),
                    polarity=item.get("polarity"),
                )
            )
    return edges


def _harvest_beam_mark_to_member(root: Path, revision: str) -> list[dict[str, Any]]:
    edges: list[dict[str, Any]] = []
    for record in _read_jsonl(root / "spatial-observations" / "candidate_groups.jsonl"):
        if str(record.get("candidate_kind") or "") != "beam":
            continue
        group_id = str(record.get("candidate_group_id") or "").strip()
        if not group_id:
            continue
        drawing = _drawing_of(record)
        for mark in record.get("member_mark_candidates") or ():
            if not isinstance(mark, Mapping):
                continue
            if not _is_leader_bound(mark):
                continue
            mark_refs = list(mark.get("evidence_refs") or ())
            left_source = _first_prefixed(mark_refs, "source-record:")
            if not left_source:
                continue
            edges.append(
                _edge(
                    revision=revision,
                    edge_type="mark_to_member",
                    left=_endpoint(
                        "mark",
                        source_record_id=left_source,
                        occurrence_id=_first_prefixed(mark_refs, "occurrence:"),
                        drawing_number=drawing,
                    ),
                    right=_endpoint(
                        "member",
                        candidate_group_id=group_id,
                        drawing_number=drawing,
                    ),
                    basis="object_end_unique",
                    producer="beam_extractor",
                    drawing_numbers=_drawings(drawing),
                    evidence_refs=_refs(mark_refs, (group_id,)),
                    mark=str(mark.get("value") or ""),
                )
            )
    return edges


def _merge_mark_to_member(root: Path, revision: str) -> list[dict[str, Any]]:
    """身份器已投影的梁号 + 对象端唯一命中的 member_mark。2+ 宿主本缝不写。"""

    existing = _harvest_beam_mark_to_member(root, revision)
    used_sources = {
        str(row.get("left", {}).get("source_record_id") or "")
        for row in existing
        if str(row.get("left", {}).get("source_record_id") or "")
    }
    seen_pairs = {
        (
            str(row.get("left", {}).get("source_record_id") or ""),
            str(row.get("right", {}).get("candidate_group_id") or ""),
        )
        for row in existing
    }
    extra: list[dict[str, Any]] = []
    for row in _harvest_member_mark_object_end(root, revision):
        source = str(row.get("left", {}).get("source_record_id") or "")
        group_id = str(row.get("right", {}).get("candidate_group_id") or "")
        if not source or source in used_sources:
            continue
        if (source, group_id) in seen_pairs:
            continue
        used_sources.add(source)
        seen_pairs.add((source, group_id))
        extra.append(row)
    return [*existing, *extra]


def _harvest_member_mark_object_end(root: Path, revision: str) -> list[dict[str, Any]]:
    """仅 member_mark + object_end + companion；唯一落入梁带或柱世界框才写边。"""

    matrices = _load_view_matrices(root)
    seated: list[dict[str, Any]] = []
    for record in _read_jsonl(root / "spatial-observations" / "candidate_groups.jsonl"):
        kind = str(record.get("candidate_kind") or "")
        if kind not in {"beam", "column"}:
            continue
        if not str(record.get("candidate_group_id") or "").strip():
            continue
        seated.append(record)
    by_drawing: dict[str, list[dict[str, Any]]] = {}
    for record in seated:
        by_drawing.setdefault(_drawing_of(record), []).append(record)

    edges: list[dict[str, Any]] = []
    for page in _read_jsonl(root / "components" / "annotation_extractor" / "observations.jsonl"):
        drawing = _drawing_of(page)
        hosts = by_drawing.get(drawing, [])
        if not hosts:
            continue
        matrix = matrices.get(drawing)
        for item in page.get("annotations") or ():
            if not isinstance(item, Mapping):
                continue
            if str(item.get("kind") or "") != "member_mark":
                continue
            if not isinstance(item.get("companion"), Mapping):
                continue
            end = item.get("object_end")
            if not isinstance(end, Sequence) or isinstance(end, (str, bytes)) or len(end) < 2:
                continue
            left_source = str(item.get("source_record_id") or "").strip()
            if not left_source:
                continue
            world = (float(end[0]), float(end[1]))
            local = None
            if matrix is not None:
                local_x, local_y, _ = apply_matrix(world, matrix)
                local = (local_x, local_y)
            hits = seated_member_hosts_hit_by_object_end(
                world,
                hosts,
                local_point=local,
            )
            if len(hits) != 1:
                continue
            host = hits[0]
            group_id = str(host.get("candidate_group_id") or "").strip()
            if not group_id:
                continue
            kind = str(host.get("candidate_kind") or "")
            producer = "column_extractor" if kind == "column" else "beam_extractor"
            edges.append(
                _edge(
                    revision=revision,
                    edge_type="mark_to_member",
                    left=_endpoint(
                        "mark",
                        source_record_id=left_source,
                        occurrence_id=item.get("occurrence_id"),
                        drawing_number=drawing,
                    ),
                    right=_endpoint(
                        "member",
                        candidate_group_id=group_id,
                        drawing_number=drawing,
                    ),
                    basis="object_end_unique",
                    producer=producer,
                    drawing_numbers=_drawings(drawing),
                    evidence_refs=_refs(
                        (left_source, item.get("occurrence_id"), group_id)
                    ),
                    mark=str(item.get("value") or ""),
                )
            )
    return edges


def _load_view_matrices(root: Path) -> dict[str, Any]:
    found: dict[str, Any] = {}
    for row in _read_jsonl(root / "spatial-observations" / "view_transforms.jsonl"):
        drawing = str(row.get("drawing_number") or "").upper()
        matrix = ((row.get("transform") or {}).get("matrix_4x4"))
        if drawing and isinstance(matrix, Sequence):
            found[drawing] = matrix
    return found


def _harvest_door_window_mark_to_member(root: Path, revision: str) -> list[dict[str, Any]]:
    """门窗边以 door/window 原生 emit 为真相。页上已有 edges[] 则收原生，缺的用 emit 补，不投影、不重复计数。"""

    from cdm_ir.disciplines.architecture.extractors.door import (
        emit_mark_to_member_edges,
        load_seating_annotations,
    )

    annotations = load_seating_annotations(root)
    native = _collect_native_door_window_edges(root)
    emitted: list[dict[str, Any]] = []
    for kind, extractor_id in (("door", "door_extractor"), ("window", "window_extractor")):
        seated = [
            record
            for page in _read_jsonl(root / "components" / extractor_id / "observations.jsonl")
            for record in (page.get("candidates") or ())
            if isinstance(record, Mapping)
        ]
        emitted.extend(
            emit_mark_to_member_edges(
                seated,
                annotations,
                producer=extractor_id,
                revision=revision,
                kind=kind,
            )
        )
    if not native:
        return emitted
    seen = {_door_window_edge_key(row) for row in native}
    extra = [row for row in emitted if _door_window_edge_key(row) not in seen]
    return [*native, *extra]


def _collect_native_door_window_edges(root: Path) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for extractor_id in ("door_extractor", "window_extractor"):
        for page in _read_jsonl(root / "components" / extractor_id / "observations.jsonl"):
            for item in page.get("edges") or ():
                if not isinstance(item, Mapping):
                    continue
                if str(item.get("edge_type") or "") != "mark_to_member":
                    continue
                if str(item.get("role") or "") == "projection":
                    continue
                found.append(dict(item))
    return found


def _door_window_edge_key(row: Mapping[str, Any]) -> tuple[str, ...]:
    left = row.get("left") if isinstance(row.get("left"), Mapping) else {}
    right = row.get("right") if isinstance(row.get("right"), Mapping) else {}
    return (
        str(row.get("status") or ""),
        str(row.get("deferred_reason") or ""),
        str(left.get("source_record_id") or ""),
        str(right.get("candidate_group_id") or ""),
        str((row.get("drawing_numbers") or [""])[0] if row.get("drawing_numbers") else ""),
    )


def _harvest_slab_mark_to_outline(root: Path, revision: str) -> list[dict[str, Any]]:
    edges: list[dict[str, Any]] = []
    for record in _read_jsonl(root / "spatial-observations" / "candidate_groups.jsonl"):
        if str(record.get("candidate_kind") or "") != "slab":
            continue
        group_id = str(record.get("candidate_group_id") or "").strip()
        if not group_id:
            continue
        drawing = _drawing_of(record)
        for mark in record.get("member_mark_candidates") or ():
            if not isinstance(mark, Mapping):
                continue
            if str(mark.get("basis") or "") != SLAB_MARK_BASIS:
                continue
            mark_refs = list(mark.get("evidence_refs") or ())
            left_source = _first_prefixed(mark_refs, "source-record:")
            if not left_source:
                continue
            outline_refs = [
                item.get("source_record_id")
                for item in (record.get("geometry_refs") or ())
                if isinstance(item, Mapping)
            ]
            edges.append(
                _edge(
                    revision=revision,
                    edge_type="mark_to_outline",
                    left=_endpoint(
                        "mark",
                        source_record_id=left_source,
                        occurrence_id=_first_prefixed(mark_refs, "occurrence:"),
                        drawing_number=drawing,
                    ),
                    right=_endpoint(
                        "outline",
                        candidate_group_id=group_id,
                        drawing_number=drawing,
                    ),
                    basis="centered_mark",
                    producer="slab_extractor",
                    drawing_numbers=_drawings(drawing),
                    evidence_refs=_refs(mark_refs, outline_refs, (group_id,)),
                    mark=str(mark.get("value") or ""),
                )
            )
    return edges


def _harvest_bubble_to_axis(root: Path, revision: str) -> list[dict[str, Any]]:
    edges: list[dict[str, Any]] = []
    for page in _read_jsonl(root / "components" / "axis_extractor" / "observations.jsonl"):
        drawing = _drawing_of(page)
        for family in ("numeric", "letter"):
            axes = [item for item in (page.get(f"{family}_axes") or ()) if isinstance(item, Mapping)]
            labels = list(page.get(f"{family}_labels") or ())
            for index, axis in enumerate(axes):
                if index >= len(labels) or not labels[index]:
                    continue
                geom = axis.get("geometry_ref") if isinstance(axis.get("geometry_ref"), Mapping) else {}
                axis_source = str(geom.get("source_record_id") or "").strip()
                axis_occ = str(geom.get("occurrence_id") or "").strip()
                if not axis_source and not axis_occ:
                    continue
                edges.append(
                    _edge(
                        revision=revision,
                        edge_type="bubble_to_axis",
                        left=_endpoint("bubble", drawing_number=drawing),
                        right=_endpoint(
                            "axis",
                            source_record_id=axis_source,
                            occurrence_id=axis_occ,
                            drawing_number=drawing,
                        ),
                        basis="axis_extension_bubble",
                        producer="axis_extractor",
                        drawing_numbers=_drawings(drawing),
                        evidence_refs=_refs((axis_source, axis_occ)),
                        mark=str(labels[index]),
                        family=family,
                    )
                )
    return edges


def _harvest_circle_to_interior_text(root: Path, revision: str) -> list[dict[str, Any]]:
    edges: list[dict[str, Any]] = []
    for page in _read_jsonl(root / "components" / "axis_extractor" / "observations.jsonl"):
        drawing = _drawing_of(page)
        for circle in page.get("index_circles") or ():
            if not isinstance(circle, Mapping):
                continue
            circle_source = str(circle.get("source_record_id") or "").strip()
            if not circle_source:
                continue
            for text_ref in circle.get("text_refs") or ():
                text_source = str(text_ref or "").strip()
                if not text_source.startswith("source-record:"):
                    continue
                edges.append(
                    _edge(
                        revision=revision,
                        edge_type="circle_to_interior_text",
                        left=_endpoint(
                            "circle",
                            source_record_id=circle_source,
                            drawing_number=drawing,
                        ),
                        right=_endpoint(
                            "text",
                            source_record_id=text_source,
                            drawing_number=drawing,
                        ),
                        basis="interior_text",
                        producer="axis_extractor",
                        drawing_numbers=_drawings(drawing),
                        evidence_refs=_refs((circle_source, text_source)),
                    )
                )
    return edges


def _harvest_sheet_to_storey(root: Path, revision: str) -> list[dict[str, Any]]:
    payload = _read_json(root / "components" / "vertical_system" / "observations.json")
    edges: list[dict[str, Any]] = []
    for item in payload.get("sheet_storey_map") or ():
        if not isinstance(item, Mapping):
            continue
        drawing = str(item.get("drawing_number") or "").strip().upper()
        basis = str(item.get("basis") or "").strip()
        if not drawing or basis not in SHEET_STOREY_BASIS:
            continue
        storeys = [
            str(storey).strip()
            for storey in (item.get("storey_ids") or ())
            if str(storey or "").strip()
        ]
        for storey_id in storeys:
            edges.append(
                _edge(
                    revision=revision,
                    edge_type="sheet_to_storey",
                    left=_endpoint("sheet", drawing_number=drawing),
                    right=_endpoint("storey", storey_id=storey_id, drawing_number=drawing),
                    basis=basis,
                    producer="vertical_system",
                    drawing_numbers=_drawings(drawing),
                    evidence_refs=_refs(item.get("evidence_refs") or ()),
                )
            )
    return edges


def edge_id_for_adjudication_case(
    case: Mapping[str, Any],
    *,
    revision: str,
) -> str:
    """案件 subject 挂的装配 edge_id。指纹排除此字段，避免回写误伤缓存。"""

    edge_type, left, right, extra = _adjudication_edge_parts(case)
    mark = extra[0] if extra else None
    return f"assembly-edge:{revision}:{edge_type}:{_digest(edge_type, left, right, mark, None)}"


def _harvest_kz_assign(root: Path, revision: str) -> list[dict[str, Any]]:
    from cdm_ir.adjudication.cases import generate_kz_cases

    verdicts = _load_verdicts(root, "kz_assign")
    edges: list[dict[str, Any]] = []
    for case in generate_kz_cases(root):
        edge_type, left, right, extra = _adjudication_edge_parts(case)
        send = bool(case.get("send_to_model"))
        verdict = _matching_verdict(case, verdicts)
        status_fields = _kz_status_fields(send=send, verdict=verdict)
        case_id = str(case.get("case_id") or "")
        edges.append(
            _edge(
                revision=revision,
                edge_type=edge_type,
                left=left,
                right=right,
                basis="adjudicated_closed_set",
                producer="kz_assign",
                drawing_numbers=_drawings_of_case(case),
                evidence_refs=_refs(
                    (left.get("source_record_id"), left.get("occurrence_id"), left.get("candidate_group_id")),
                    (right.get("source_record_id"),),
                    case.get("allowed_evidence_refs") or (),
                ),
                status=status_fields["status"],
                case_ref=case_id,
                deferred_reason=status_fields.get("deferred_reason"),
                option_id=status_fields.get("option_id"),
                mark=extra[0] if extra else None,
            )
        )
    return edges


def _harvest_cross_page_same_mark(root: Path, revision: str) -> list[dict[str, Any]]:
    from cdm_ir.adjudication.cases import generate_cross_page_cases

    edges: list[dict[str, Any]] = []
    for case in generate_cross_page_cases(root):
        edge_type, left, right, extra = _adjudication_edge_parts(case)
        mark = extra[0] if extra else str((case.get("subject") or {}).get("member_mark") or "")
        edges.append(
            _edge(
                revision=revision,
                edge_type=edge_type,
                left=left,
                right=right,
                basis="adjudicated_closed_set",
                producer="cross_page_reconcile",
                drawing_numbers=_drawings_of_case(case),
                evidence_refs=_refs(
                    (left.get("source_record_id"), right.get("source_record_id")),
                    case.get("allowed_evidence_refs") or (),
                ),
                status="deferred",
                case_ref=str(case.get("case_id") or ""),
                deferred_reason="awaiting_cross_page_reconcile",
                dual="pending_dual",
                mark=mark,
            )
        )
    return edges


def _adjudication_edge_parts(
    case: Mapping[str, Any],
) -> tuple[str, dict[str, Any], dict[str, Any], tuple[str, ...]]:
    case_type = str(case.get("case_type") or "")
    subject = case.get("subject") if isinstance(case.get("subject"), Mapping) else {}
    drawings = _drawings_of_case(case)
    if case_type == "kz_assign":
        left = _endpoint(
            "column",
            source_record_id=subject.get("source_record_id"),
            occurrence_id=subject.get("occurrence_id"),
            candidate_group_id=subject.get("candidate_group_ref"),
            drawing_number=drawings[0] if drawings else "",
        )
        seated = next(
            (
                item
                for item in (case.get("evidence") or ())
                if isinstance(item, Mapping) and item.get("role") == "w01_seated_column"
            ),
            None,
        )
        if isinstance(seated, Mapping) and case.get("send_to_model"):
            facts = seated.get("facts") if isinstance(seated.get("facts"), Mapping) else {}
            right = _endpoint(
                "seated_column",
                source_record_id=seated.get("ref"),
                drawing_number=facts.get("drawing_number") or "W01",
            )
        else:
            right = _endpoint("not_kz", drawing_number=drawings[0] if drawings else "")
        return "kz_assign", left, right, ()
    if case_type == "cross_page_reconcile":
        by_page: dict[str, Mapping[str, Any]] = {}
        for item in case.get("evidence") or ():
            if not isinstance(item, Mapping):
                continue
            if not str(item.get("role") or "").endswith("_member"):
                continue
            facts = item.get("facts") if isinstance(item.get("facts"), Mapping) else {}
            drawing = str(facts.get("drawing_number") or "").strip().upper()
            if drawing and drawing not in by_page:
                by_page[drawing] = item
        pages = sorted(by_page)
        left_item = by_page[pages[0]] if len(pages) >= 1 else {}
        right_item = by_page[pages[1]] if len(pages) >= 2 else {}
        mark = str(subject.get("member_mark") or "")
        left = _endpoint(
            "member",
            source_record_id=left_item.get("ref") if isinstance(left_item, Mapping) else None,
            drawing_number=pages[0] if pages else "",
        )
        right = _endpoint(
            "member",
            source_record_id=right_item.get("ref") if isinstance(right_item, Mapping) else None,
            drawing_number=pages[1] if len(pages) >= 2 else "",
        )
        return "cross_page_same_mark", left, right, (mark,)
    raise ValueError(f"不是裁决边案件: {case_type}")


def _harvest_dimension_edges(root: Path, revision: str) -> list[dict[str, Any]]:
    from cdm_ir.spatial.dimension_semantics import emit_dimension_assembly_edges

    edges: list[dict[str, Any]] = []
    for page in _read_jsonl(root / "components" / "dimension_extractor" / "observations.jsonl"):
        drawing = _drawing_of(page)
        edges.extend(
            emit_dimension_assembly_edges(
                page.get("dimensions") or (),
                revision=revision,
                drawing_number=drawing,
            )
        )
    return edges


def _harvest_bubble_to_detail(root: Path, revision: str) -> list[dict[str, Any]]:
    """只投影 index_crossref 已 bound 的链。unresolved 不产 bound，不就近猜页。"""

    payload = _read_json(root / "components" / "index_crossref" / "observations.json")
    edges: list[dict[str, Any]] = []
    for link in payload.get("links") or ():
        edge = _project_crossref_link(link, revision)
        if edge is not None:
            edges.append(edge)
    return edges


def _project_crossref_link(link: Any, revision: str) -> dict[str, Any] | None:
    if not isinstance(link, Mapping):
        return None
    if str(link.get("edge_type") or "") != "bubble_to_detail":
        return None
    if str(link.get("status") or "") != "bound":
        return None
    basis = str(link.get("basis") or "")
    dual = str(link.get("dual") or "")
    if basis in FORBIDDEN_BASIS:
        raise ValueError(f"禁止 basis: {basis}")
    if basis not in CROSSREF_BOUND_BASIS:
        return None
    if dual not in CROSSREF_DUALS:
        return None
    left = link.get("left") if isinstance(link.get("left"), Mapping) else {}
    right = link.get("right") if isinstance(link.get("right"), Mapping) else {}
    left_source = str(left.get("source_record_id") or "").strip()
    if not left_source.startswith("source-record:"):
        return None
    right_ep = _crossref_right_endpoint(right)
    if right_ep is None:
        return None
    left_drawing = str(left.get("drawing_number") or "").strip().upper()
    drawings = _crossref_drawings(link, left_drawing, str(right_ep.get("drawing_number") or ""))
    return _edge(
        revision=revision,
        edge_type="bubble_to_detail",
        left=_endpoint(
            "index_bubble",
            source_record_id=left_source,
            occurrence_id=left.get("occurrence_id"),
            drawing_number=left_drawing,
        ),
        right=right_ep,
        basis=basis,
        producer="index_crossref",
        drawing_numbers=drawings,
        evidence_refs=_refs(
            link.get("evidence_refs") or (),
            (
                left_source,
                left.get("occurrence_id"),
                right_ep.get("source_record_id"),
                right_ep.get("occurrence_id"),
            ),
        ),
        dual=dual,
        mark=left.get("mark"),
        sequence=right.get("sequence"),
        link_ref=link.get("link_id"),
    )


def _crossref_right_endpoint(right: Mapping[str, Any]) -> dict[str, Any] | None:
    role = str(right.get("role") or "").strip()
    drawing = str(right.get("drawing_number") or "").strip().upper()
    occurrence = str(right.get("occurrence_id") or "").strip()
    source = str(right.get("source_record_id") or "").strip()
    if role == "target_page":
        if not drawing:
            return None
        return _endpoint(
            "target_page",
            drawing_number=drawing,
            occurrence_id=occurrence if occurrence.startswith("occurrence:") else None,
        )
    if role == "detail_region":
        if not source.startswith("source-record:"):
            return None
        return _endpoint(
            "detail_region",
            source_record_id=source,
            occurrence_id=occurrence if occurrence.startswith("occurrence:") else None,
            drawing_number=drawing,
        )
    return None


def _crossref_drawings(link: Mapping[str, Any], *fallback: str) -> list[str]:
    found: list[str] = []
    for item in list(link.get("drawing_numbers") or ()) + list(fallback):
        token = str(item or "").strip().upper()
        if token and token not in found:
            found.append(token)
    return found


def _harvest_member_to_storey(root: Path, revision: str) -> list[dict[str, Any]]:
    """有唯一 sheet_to_storey 的平面页，板/梁/柱/selected 墙叶各一条边。不写候选 storey_ref。"""

    unique = _unique_sheet_storey_map(root)
    if not unique:
        return []
    edges: list[dict[str, Any]] = []
    for record in _read_jsonl(root / "spatial-observations" / "candidate_groups.jsonl"):
        kind = str(record.get("candidate_kind") or "")
        if kind not in MEMBER_TO_STOREY_KINDS:
            continue
        if kind == "wall_leaf" and _wall_resolution_status(record) != "selected":
            continue
        group_id = str(record.get("candidate_group_id") or "").strip()
        if not group_id.startswith("candidate-group:"):
            continue
        drawing = _drawing_of(record)
        link = unique.get(drawing)
        if link is None:
            continue
        storey_id, basis, evidence = link
        edges.append(
            _edge(
                revision=revision,
                edge_type="member_to_storey",
                left=_endpoint(
                    "member",
                    candidate_group_id=group_id,
                    drawing_number=drawing,
                ),
                right=_endpoint(
                    "storey",
                    storey_id=storey_id,
                    drawing_number=drawing,
                ),
                basis=basis,
                producer=MEMBER_TO_STOREY_PRODUCER[kind],
                drawing_numbers=_drawings(drawing),
                evidence_refs=_refs(evidence, (group_id,)),
            )
        )
    return edges


def _unique_sheet_storey_map(root: Path) -> dict[str, tuple[str, str, list[str]]]:
    """只收已能投影为 sheet_to_storey、且该页只有一层的映射。多层页不发明绑定。"""

    payload = _read_json(root / "components" / "vertical_system" / "observations.json")
    found: dict[str, tuple[str, str, list[str]]] = {}
    for item in payload.get("sheet_storey_map") or ():
        if not isinstance(item, Mapping):
            continue
        drawing = str(item.get("drawing_number") or "").strip().upper()
        basis = str(item.get("basis") or "").strip()
        if not drawing or basis not in SHEET_STOREY_BASIS:
            continue
        storeys = [
            str(storey).strip()
            for storey in (item.get("storey_ids") or ())
            if str(storey or "").strip()
        ]
        if len(storeys) != 1:
            continue
        found[drawing] = (storeys[0], basis, list(item.get("evidence_refs") or ()))
    return found


def _wall_resolution_status(record: Mapping[str, Any]) -> str:
    identity = record.get("identity") if isinstance(record.get("identity"), Mapping) else {}
    resolution = (
        identity.get("wall_resolution")
        if isinstance(identity.get("wall_resolution"), Mapping)
        else None
    )
    if not isinstance(resolution, Mapping):
        resolution = (
            record.get("wall_resolution")
            if isinstance(record.get("wall_resolution"), Mapping)
            else {}
        )
    return str((resolution or {}).get("status") or "").strip()


def _harvest_opening_to_wall_host(root: Path, revision: str) -> list[dict[str, Any]]:
    """只投影固体产物里已切线入墙的洞。未宿主不产边，不就近补宿主。"""

    edges: list[dict[str, Any]] = []
    for row in _read_jsonl(root / "components" / "solid_objects" / "observations.jsonl"):
        voids = row.get("boolean_voids") or ()
        if not voids:
            continue
        wall_id = str(row.get("candidate_group_id") or "").strip()
        if not wall_id.startswith("candidate-group:"):
            continue
        drawing = _drawing_of(row) or _drawing_of({"candidate_group_id": wall_id})
        for void in voids:
            if not isinstance(void, Mapping):
                continue
            opening_ref = str(void.get("opening_ref") or "").strip()
            if not opening_ref.startswith("candidate-group:"):
                continue
            opening_drawing = (
                _drawing_of({"candidate_group_id": opening_ref}) or drawing
            )
            edges.append(
                _edge(
                    revision=revision,
                    edge_type="opening_to_wall_host",
                    left=_endpoint(
                        "opening",
                        candidate_group_id=opening_ref,
                        drawing_number=opening_drawing,
                    ),
                    right=_endpoint(
                        "wall",
                        candidate_group_id=wall_id,
                        drawing_number=drawing or opening_drawing,
                    ),
                    basis="cut_in_wall_band",
                    producer="solid_objects",
                    drawing_numbers=_drawings(opening_drawing or drawing),
                    evidence_refs=_refs((opening_ref, wall_id)),
                )
            )
    return edges


def _kz_status_fields(*, send: bool, verdict: Mapping[str, Any] | None) -> dict[str, str]:
    if not send:
        return {"status": "unbound_legal"}
    if verdict is not None and str(verdict.get("verdict") or "").strip():
        payload = {"status": "adjudicated"}
        option_id = str(verdict.get("option_id") or "").strip()
        if option_id:
            payload["option_id"] = option_id
        return payload
    return {"status": "deferred", "deferred_reason": "awaiting_adjudication"}


def _matching_verdict(
    case: Mapping[str, Any],
    verdicts: Mapping[str, Mapping[str, Any]],
) -> Mapping[str, Any] | None:
    row = verdicts.get(str(case.get("case_id") or ""))
    if not isinstance(row, Mapping):
        return None
    expected = str(case.get("case_fingerprint") or "")
    found = str(row.get("case_fingerprint") or "")
    if expected and found and expected != found:
        return None
    return row


def _load_verdicts(root: Path, case_type: str) -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for row in _read_jsonl(root / "adjudication" / "verdicts" / f"{case_type}.jsonl"):
        case_id = str(row.get("case_id") or "").strip()
        if case_id:
            found[case_id] = row
    return found


def _drawings_of_case(case: Mapping[str, Any]) -> list[str]:
    found: list[str] = []
    for item in case.get("drawing_numbers") or ():
        token = str(item or "").strip().upper()
        if token and token not in found:
            found.append(token)
    return found


def _edge(
    *,
    revision: str,
    edge_type: str,
    left: Mapping[str, Any],
    right: Mapping[str, Any],
    basis: str,
    producer: str,
    drawing_numbers: list[str],
    evidence_refs: Sequence[str],
    status: str = "bound",
    **extra: Any,
) -> dict[str, Any]:
    if edge_type not in HARVEST_EDGE_TYPES:
        raise ValueError(f"harvest 闭集外的 edge_type: {edge_type}")
    if basis == "score_window" and status == "bound":
        raise ValueError("score_window 不得与 status=bound 共存")
    digest = _digest(edge_type, left, right, extra.get("mark"), extra.get("family"))
    payload: dict[str, Any] = {
        "schema_id": SCHEMA_ID,
        "schema_version": SCHEMA_VERSION,
        "edge_id": f"assembly-edge:{revision}:{edge_type}:{digest}",
        "edge_type": edge_type,
        "left": dict(left),
        "right": dict(right),
        "basis": basis,
        "status": status,
        "producer": producer,
        "drawing_numbers": drawing_numbers,
        "evidence_refs": list(evidence_refs),
        "role": "projection",
        "projects_from": PROJECTS_FROM[edge_type],
    }
    for key, value in extra.items():
        if value is not None and value != "":
            payload[key] = value
    validate_assembly_edge(payload)
    return payload


def _endpoint(role: str, **keys: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {"role": role}
    for key in (
        "source_record_id",
        "occurrence_id",
        "candidate_group_id",
        "drawing_number",
        "storey_id",
    ):
        value = keys.get(key)
        if isinstance(value, str) and value.strip():
            payload[key] = value.strip()
    return payload


def _is_leader_bound(mark: Mapping[str, Any]) -> bool:
    basis = str(mark.get("basis") or "").lower()
    return any(token in basis for token in LEADER_BASIS_TOKENS)


def _drawing_of(record: Mapping[str, Any]) -> str:
    raw = record.get("drawing_number")
    if raw:
        return str(raw).upper()
    match = DRAWING_RE.search(str(record.get("view_placement_ref") or ""))
    if match:
        return match.group(1).upper()
    parts = str(record.get("candidate_group_id") or "").split(":")
    if len(parts) >= 3:
        return parts[2].upper()
    return ""


def _drawings(drawing: str) -> list[str]:
    token = str(drawing or "").strip().upper()
    return [token] if token else []


def _first_prefixed(values: Sequence[Any], prefix: str) -> str:
    for item in values:
        text = str(item or "").strip()
        if text.startswith(prefix):
            return text
    return ""


def _refs(*groups: Iterable[Any]) -> list[str]:
    found: list[str] = []
    for group in groups:
        for item in group:
            text = str(item or "").strip()
            if text.startswith(SOURCE_PREFIXES) and text not in found:
                found.append(text)
    return found


def _digest(edge_type: str, left: Mapping[str, Any], right: Mapping[str, Any], *extra: Any) -> str:
    parts = [edge_type]
    for endpoint in (left, right):
        for key in (
            "role",
            "source_record_id",
            "occurrence_id",
            "candidate_group_id",
            "drawing_number",
            "storey_id",
        ):
            parts.append(str(endpoint.get(key) or ""))
    parts.extend(str(item or "") for item in extra)
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:12]


def _revision_key(root: Path) -> str:
    path = root / "presenter-view" / "manifest.json"
    if path.is_file():
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            payload = {}
        rev = str(payload.get("revision_key") or "")
        if re.fullmatch(r"[0-9a-f]+", rev):
            return rev
    return "unknown"


def _count_edges(edges: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, int]]:
    counts = {edge_type: {status: 0 for status in EDGE_STATUSES} for edge_type in HARVEST_EDGE_TYPES}
    for row in edges:
        edge_type = str(row.get("edge_type") or "")
        status = str(row.get("status") or "")
        if edge_type in counts and status in counts[edge_type]:
            counts[edge_type][status] += 1
    return counts


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as handle:
        for raw in handle:
            line = raw.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict):
                rows.append(item)
    return rows


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="从现网产物 harvest assembly_index，只写该目录。")
    parser.add_argument("--root", action="append", required=True, help="outputs/<project>，可重复")
    args = parser.parse_args(list(argv) if argv is not None else None)
    for raw in args.root:
        summary = run_project_assembly_index(raw)
        print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
