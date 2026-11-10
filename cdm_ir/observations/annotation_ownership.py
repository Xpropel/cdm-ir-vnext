"""标注复合对象：先拼「字 + 伴生路径」，再指向唯一宿主。

柱号、梁平法、承台编号、后续墙号走同一套原语。图层名和 DXF 类型
只是路径的编码，不是规则本身。禁止就近距离回退。
"""

from __future__ import annotations

from typing import Any, Callable, Sequence

import cdm_ir.observations.frames as frames
from cdm_ir.observations.annotation_analyzer import (
    Annotation,
    AnnotationSegment,
    bind_object_end,
    disambiguate_hosts_by_approach,
    identify_annotation_segments,
    resolve_polarity,
)
from cdm_ir.observations.frames import BeamRun, ViewLine

__all__ = [
    "Annotation",
    "AnnotationSegment",
    "assemble_annotations",
    "bind_annotations_to_beam_runs",
    "bind_annotations_to_polygon_hosts",
    "bind_object_end",
    "identify_annotation_segments",
    "resolve_polarity",
]


def assemble_annotations(
    marks: Sequence[Any],
    paths: Sequence[ViewLine],
    *,
    text_bbox_fn: Callable[[Any], Sequence[float]],
    layer_fn: Callable[[Any], str],
    text_center_fn: Callable[[Any], Sequence[float]] | None = None,
    text_height_fn: Callable[[Any], float | None] | None = None,
    text_tol: float | None = None,
) -> list[Annotation]:
    """步骤 B：认出近旁指示路径，按头尾极性配一字一路。"""

    return identify_annotation_segments(
        marks,
        paths,
        text_bbox_fn=text_bbox_fn,
        layer_fn=layer_fn,
        text_center_fn=text_center_fn,
        text_height_fn=text_height_fn,
        text_tol=text_tol,
    )


def bind_annotations_to_polygon_hosts(
    annotations: Sequence[Annotation],
    hosts: Sequence[Any],
    *,
    vertices_fn: Callable[[Any], Sequence[Sequence[float]]] | None = None,
    host_id_fn: Callable[[Any], int] | None = None,
) -> dict[int, tuple[Any, ViewLine | None]]:
    """步骤 C：对象端落到唯一多边形；无路径则字心唯一包含。"""

    vertices_of = vertices_fn or _default_polygon_vertices
    identity = host_id_fn or id
    return _bind_annotations(
        annotations,
        hosts,
        host_id_fn=identity,
        anchor_hits_fn=lambda point, annotation: _polygon_anchor_hits(
            point, hosts, vertices_of, frames.indicator_host_tol(annotation.text_size)
        ),
        contains_hits_fn=lambda point: _polygon_contains_hits(point, hosts, vertices_of),
        occupy_host=True,
        key_by_mark=False,
    )


def bind_annotations_to_beam_runs(
    annotations: Sequence[Annotation],
    runs: Sequence[BeamRun],
    *,
    band_tol: float = frames.LEADER_BAND_TOL,
    along_tol: float = frames.LEADER_ALONG_TOL,
) -> dict[int, tuple[BeamRun, ViewLine | None]]:
    """步骤 C 的梁带版：宿主测试用 ``BeamRun.contains_anchor``。

    返回 mark_id → (run, path)。同一道梁可接多条标注，不占用宿主。
    """

    return _bind_annotations(
        annotations,
        runs,
        host_id_fn=id,
        anchor_hits_fn=lambda point, _annotation: [
            run
            for run in runs
            if run.contains_anchor(point, band_tol=band_tol, along_tol=along_tol)
        ],
        contains_hits_fn=lambda point: [
            run
            for run in runs
            if run.contains_anchor(point, band_tol=band_tol, along_tol=along_tol)
        ],
        occupy_host=False,
        key_by_mark=True,
        disambiguate_fn=lambda segment, hits: disambiguate_hosts_by_approach(
            segment, hits, orientation_fn=lambda run: run.orientation
        ),
    )


def _bind_annotations(
    annotations: Sequence[Annotation],
    hosts: Sequence[Any],
    *,
    host_id_fn: Callable[[Any], int],
    anchor_hits_fn: Callable[[tuple[float, float], Annotation], Sequence[Any]],
    contains_hits_fn: Callable[[tuple[float, float]], Sequence[Any]],
    occupy_host: bool,
    key_by_mark: bool,
    disambiguate_fn: Callable[[AnnotationSegment, Sequence[Any]], Any | None]
    | None = None,
) -> dict[int, tuple[Any, ViewLine | None]]:
    assigned: dict[int, tuple[Any, ViewLine | None]] = {}
    used_marks: set[int] = set()
    used_hosts: set[int] = set()
    used_parts: set[str] = set()

    def take(host: Any, annotation: Annotation, path: ViewLine | None) -> None:
        payload = (host, path) if key_by_mark else (annotation.mark, path)
        assigned[id(annotation.mark) if key_by_mark else host_id_fn(host)] = payload
        used_marks.add(id(annotation.mark))
        if occupy_host:
            used_hosts.add(host_id_fn(host))
        if path is not None:
            used_parts.update(frames.leader_part_handles(path.handle))

    pending_contains: list[Annotation] = []
    for annotation in annotations:
        text_tol = frames.indicator_text_tol(annotation.text_size)
        hits_fn = lambda point, _annotation=annotation: anchor_hits_fn(point, _annotation)
        candidates = list(annotation.candidate_segments)
        if not candidates and annotation.companion_path is not None:
            candidates = [
                annotation.segment
                or resolve_polarity(
                    annotation.companion_path, annotation.text_bbox, text_tol=text_tol
                )
            ]
        bound = False
        passes = (None, disambiguate_fn) if disambiguate_fn is not None else (None,)
        for current_disambiguate in passes:
            if bound:
                break
            for segment in candidates:
                path = segment.path
                if frames.leader_text_distance(path, annotation.text_bbox) > text_tol:
                    continue
                parts = frames.leader_part_handles(path.handle)
                if id(annotation.mark) in used_marks or parts & used_parts:
                    continue
                host = bind_object_end(
                    segment,
                    hosts,
                    hits_fn,
                    disambiguate_fn=current_disambiguate,
                )
                if host is None:
                    continue
                host_key = host_id_fn(host)
                if occupy_host and host_key in used_hosts:
                    continue
                take(host, annotation, path)
                bound = True
                break
        if not bound:
            pending_contains.append(annotation)

    for annotation in pending_contains:
        if id(annotation.mark) in used_marks:
            continue
        hits = list(contains_hits_fn(annotation.text_center))
        if len(hits) != 1:
            continue
        host = hits[0]
        host_key = host_id_fn(host)
        if occupy_host and host_key in used_hosts:
            continue
        take(host, annotation, None)
    return assigned


def _polygon_anchor_hits(
    point: Sequence[float],
    hosts: Sequence[Any],
    vertices_fn: Callable[[Any], Sequence[Sequence[float]]],
    host_tol: float,
) -> list[Any]:
    hits: list[Any] = []
    for host in hosts:
        vertices = list(vertices_fn(host))
        if len(vertices) < 3:
            continue
        if frames.point_in_ring(point, vertices):
            hits.append(host)
            continue
        if frames.point_ring_distance(point, vertices) <= host_tol:
            hits.append(host)
    return hits


def _polygon_contains_hits(
    point: Sequence[float],
    hosts: Sequence[Any],
    vertices_fn: Callable[[Any], Sequence[Sequence[float]]],
) -> list[Any]:
    return [
        host
        for host in hosts
        if len(list(vertices_fn(host))) >= 3
        and frames.point_in_ring(point, vertices_fn(host))
    ]


def _default_polygon_vertices(host: Any) -> list[tuple[float, float]]:
    if isinstance(host, dict):
        points = host.get("local_points") or host.get("vertices") or ()
    else:
        points = getattr(host, "vertices", ())
        if callable(points):
            points = points()
    return [
        (float(point[0]), float(point[1]))
        for point in points
        if isinstance(point, Sequence) and len(point) >= 2
    ]
