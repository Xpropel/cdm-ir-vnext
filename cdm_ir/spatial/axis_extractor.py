"""轴线提取器：单页观察 + 多级保底，不在一页上强制交一套完整轴网。

对齐图签阶梯（title_block_ladder）：一种方法失效时降到下一级，
整页不因此瘫痪。说明/清单/纯详图不跑。

级次（discuss.md 7.3，几何规则已纠正）：

1. 主图层 ``ANNO-AXIS`` / ``A-Grid`` / ``轴网`` —— 不再用「贯穿图框 ≥70%」。
   轴网罩的是房子，不是图框；测试图2 竖轴只占图框高约 1/3。
2. 弱图层 ``AXIS`` / ``GRID`` / ``轴``，但排除 ``DETL-AXIS``，再用开间聚类丢掉
   远离主簇的图框线。
3. 纯几何：正交长线 + 开间聚类（图层名全失效时的保底）。
4. 本页升号：轴号泡（CIRCLE+端点延长+圆内短文字）→ TCH 直读。近旁文字只帮分族，不写号。
5. 跨页开间是并列的第二条路，不是本阶梯的最后一级：单页成族则验证，
   单页不成族才补；至少 4 页成族才能启用；两条都定不了就是没有轴网。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Sequence

from cdm_ir.core.facts import load_cad_facts
from cdm_ir.core.io import component_write_escape
from cdm_ir.core.io import read_jsonl as _read_jsonl
from cdm_ir.core.io import write_json as _write_json
from cdm_ir.core.io import write_jsonl as _write_jsonl
from cdm_ir.core.revision import revision_key as _revision_key
from cdm_ir.spatial.axis_dimension import (
    apply_dimension_corroboration,
    load_dimension_assembly,
)
from cdm_ir.spatial.axis_merge import merge_local_and_consensus
from cdm_ir.spatial.axis_geometry import (
    DEFAULT_SHEET_SCALE,
    collect_index_circles,
    collect_symbol_template_refs,
    collect_view_axis_labels,
    collect_view_circles,
    collect_view_lines,
    collect_view_symbol_texts,
    deduplicate_family,
    match_axis_labels,
    order_family,
    orthogonal_families,
    overlay_insert_source_refs,
    page_key,
    pair_axis_bubbles,
    parse_sheet_scale,
    shared_scale,
    swap_axis_families,
    view_basis,
)
from cdm_ir.spatial.axis_labels import (
    EVIDENCED_FEATURE,
    TchLabelCache,
    apply_label_map,
    apply_tch_upgrades,
    empty_states,
)
from cdm_ir.spatial.extractor_io import (
    KEEP_DIMENSION_TITLE_MARKERS,
    notes_skip_reason,
)


DETAIL_LAYER_MARKERS = ("DETL-AXIS", "DETL_AXIS", "DETAIL-AXIS", "详图轴")
PRIMARY_LAYER_MARKERS = (
    "ANNO-AXIS",
    "ANNO_AXIS",
    "A-GRID",
    "A_GRID",
    "轴网",
    "S-GRID",
    "S_GRID",
)
TOKEN_LAYER_MARKERS = ("GRID", "AXIS", "轴")

MIN_BAY_MM = 1500.0
MAX_BAY_MM = 12000.0
MIN_FALLBACK_LENGTH_MM = 2000.0
POSITION_MATCH_TOL_MM = 200.0


def sheet_skip_reason(context: Mapping[str, Any]) -> str | None:
    """通道分流统一走 notes_skip_reason；立面/剖面/纯详图页是轴提取器自己的追加规则。"""

    reason = notes_skip_reason(context)
    if reason is not None:
        return reason
    view_type = str(context.get("view_type") or "")
    if view_type in {"elevation", "section"}:
        return "skipped_elevation"
    title = "".join(
        str(context.get(key) or "")
        for key in ("original_title", "normalized_title", "declared_title")
    )
    if "平面" not in title and any(
        marker in title for marker in KEEP_DIMENSION_TITLE_MARKERS
    ):
        return "skipped_detail"
    return None


def sheet_accepts_axis_extraction(context: Mapping[str, Any]) -> bool:
    return sheet_skip_reason(context) is None


def layer_role(layer_name: str) -> str:
    """图层角色：primary / token / detail / other。含 AXIS 不等于结构轴。"""

    raw = str(layer_name or "")
    upper = raw.upper()
    if any(marker in raw for marker in ("尺寸", "标注")) or any(
        marker in upper for marker in ("DIMS", "DIM-", "-DIM", "NUMB")
    ):
        return "other"
    if any(marker in upper or marker in raw for marker in DETAIL_LAYER_MARKERS):
        return "detail"
    if any(marker in upper or marker in raw for marker in PRIMARY_LAYER_MARKERS):
        return "primary"
    if "轴网" in raw or raw.endswith("轴线") or raw.endswith("轴"):
        return "primary"
    if any(marker in upper for marker in TOKEN_LAYER_MARKERS):
        return "token"
    return "other"


def world_bay_window(scale: float) -> tuple[float, float]:
    """开间窗口本是实物毫米，图上量出来的却是世界单位。按图幅比例换算。

    世界坐标就是实物毫米时（1:100 图按毫米画）scale 是 100，换算系数为 1，
    历史行为逐位不变；世界坐标已经是纸面毫米时（1:1 图幅）scale 是 1，
    同一根 6m 开间在图上只有 60 个单位，窗口必须一起缩小才量得到。
    """

    ratio = world_unit_ratio(scale)
    return MIN_BAY_MM * ratio, MAX_BAY_MM * ratio


def world_unit_ratio(scale: float) -> float:
    """一实物毫米在这张图的世界坐标里占几个单位。"""

    value = float(scale) if scale else 0.0
    return value / DEFAULT_SHEET_SCALE if value > 0 else 1.0


def compact_position_cluster(
    positions: Sequence[float],
    *,
    min_bay: float = MIN_BAY_MM,
    max_bay: float = MAX_BAY_MM,
) -> list[float]:
    """保留最大的结构开间簇；远离主簇的孤立线（图框/详图）丢掉。"""

    ordered = sorted({round(float(value), 3) for value in positions})
    if len(ordered) <= 1:
        return list(ordered)
    clusters: list[list[float]] = [[ordered[0]]]
    for value in ordered[1:]:
        gap = value - clusters[-1][-1]
        if gap < min_bay:
            continue
        if gap <= max_bay:
            clusters[-1].append(value)
        else:
            clusters.append([value])
    return max(clusters, key=lambda item: (len(item), item[-1] - item[0]))


def align_positions_to_reference(
    reference: Sequence[float],
    observed: Sequence[float],
    *,
    tolerance: float = POSITION_MATCH_TOL_MM,
) -> list[int] | None:
    """在 observed 里找出与 reference 间距一致的子集，返回 observed 下标（参考轴顺序）。"""

    if len(reference) < 2 or len(observed) < 2:
        return None
    ref = [float(value) for value in reference]
    obs = [float(value) for value in observed]
    offsets = [value - ref[0] for value in ref]
    best: list[int] | None = None
    for origin in obs:
        matched: list[int] = []
        used: set[int] = set()
        for offset in offsets:
            target = origin + offset
            nearest = None
            for index, value in enumerate(obs):
                if index in used:
                    continue
                error = abs(value - target)
                if error <= tolerance and (nearest is None or error < nearest[0]):
                    nearest = (error, index)
            if nearest is None:
                break
            used.add(nearest[1])
            matched.append(nearest[1])
        if len(matched) != len(ref):
            continue
        if best is None or matched[0] < best[0]:
            best = matched
    if best is not None:
        return best
    if len(obs) < len(ref):
        return _align_observed_subset(ref, obs, tolerance=tolerance)
    return None


def extract_sheet_axes(
    context: Mapping[str, Any],
    *,
    revision_key: str,
    objects: Sequence[Mapping[str, Any]],
    objects_by_ref: Mapping[str, Mapping[str, Any]],
    occurrences: Sequence[Mapping[str, Any]],
    geometries: Mapping[str, Mapping[str, Any]],
    transforms: Mapping[str, Any],
    tch_cache: TchLabelCache | None = None,
    presenter_sheet: Any = None,
) -> dict[str, Any] | None:
    """提取一页轴线。说明/清单/纯详图返回 None；结构平面找不到轴则返回空观察。"""

    if not sheet_accepts_axis_extraction(context):
        return None
    view_bbox = _require_bbox(context.get("bbox"))
    if view_bbox is None:
        return _empty_observation(context, method="no_view_bbox")

    lines = collect_view_lines(
        context,
        view_bbox=view_bbox,
        revision_key=revision_key,
        objects_by_ref=objects_by_ref,
        occurrences=occurrences,
        geometries=geometries,
        transforms=transforms,
        layer_role=layer_role,
    )
    if presenter_sheet is not None:
        from cdm_ir.evidence.compat import overlay_axis_linetypes

        lines = overlay_axis_linetypes(lines, presenter_sheet)
    labels = collect_view_axis_labels(
        view_bbox,
        objects,
        occurrences,
        objects_by_ref,
        revision_key,
    )
    circles = collect_view_circles(
        context,
        view_bbox=view_bbox,
        revision_key=revision_key,
        objects_by_ref=objects_by_ref,
        occurrences=occurrences,
        geometries=geometries,
        transforms=transforms,
    )
    fallback_floor = MIN_FALLBACK_LENGTH_MM * world_unit_ratio(parse_sheet_scale(context))
    attempts = (
        ("primary_layer", [item for item in lines if item["layer_role"] == "primary"], False),
        ("token_layer_clustered", [item for item in lines if item["layer_role"] == "token"], True),
        (
            "geometric_clustered",
            [
                item
                for item in lines
                if item["layer_role"] != "detail" and item["length"] >= fallback_floor
            ],
            True,
        ),
    )
    last_partial: dict[str, Any] | None = None
    for method, candidates, cluster in attempts:
        detection = _families_from_lines(
            context,
            candidates,
            labels,
            circles,
            view_bbox=view_bbox,
            cluster=cluster,
        )
        if detection is None:
            continue
        detection["recognition_basis"]["method"] = method
        detection["recognition_basis"]["through_frame_ratio_used"] = False
        apply_tch_upgrades(detection, cache=tch_cache, revision_key=revision_key)
        _attach_symbol_evidence(
            detection,
            context=context,
            revision_key=revision_key,
            objects=objects,
            objects_by_ref=objects_by_ref,
            occurrences=occurrences,
            geometries=geometries,
            circles=circles,
        )
        numeric_n = len(detection["numeric_axes"])
        letter_n = len(detection["letter_axes"])
        if numeric_n >= 2 and letter_n >= 2:
            detection["status"] = (
                "labelled" if detection["observed_label_count"] else "families_formed"
            )
            return detection
        last_partial = detection
    if last_partial is not None:
        last_partial["status"] = "partial"
        return last_partial
    empty = _empty_observation(context, method="no_axis_family")
    _attach_symbol_evidence(
        empty,
        context=context,
        revision_key=revision_key,
        objects=objects,
        objects_by_ref=objects_by_ref,
        occurrences=occurrences,
        geometries=geometries,
        circles=circles,
    )
    return empty


def align_detection_to_reference(
    detection: Mapping[str, Any],
    reference_x: Sequence[float],
    reference_y: Sequence[float],
) -> dict[str, Any] | None:
    """把一页检出的轴裁成与参考轴网对齐的子集。对不上返回 None。"""

    aligned = _align_detection_once(detection, reference_x, reference_y)
    if aligned is not None:
        return aligned
    swapped = swap_axis_families(detection)
    return _align_detection_once(swapped, reference_x, reference_y)


def _align_detection_once(
    detection: Mapping[str, Any],
    reference_x: Sequence[float],
    reference_y: Sequence[float],
) -> dict[str, Any] | None:
    basis = view_basis(detection)
    if basis is None:
        return None
    exact = shared_scale(
        reference_x,
        reference_y,
        basis["x_positions"],
        basis["y_positions"],
    )
    if exact is not None:
        aligned = dict(detection)
        aligned["alignment"] = {
            "kind": "equal_count",
            "scale": exact,
        }
        return aligned

    view_x = [
        _project(item["midpoint"], basis["x_unit"])
        for item in detection["numeric_axes"]
    ]
    view_y = [
        _project(item["midpoint"], basis["y_unit"])
        for item in detection["letter_axes"]
    ]
    x_indices = align_positions_to_reference(reference_x, view_x)
    y_indices = align_positions_to_reference(reference_y, view_y)
    if x_indices is None or y_indices is None:
        return None
    numeric = [detection["numeric_axes"][index] for index in x_indices]
    letter = [detection["letter_axes"][index] for index in y_indices]
    trimmed = dict(detection)
    trimmed["numeric_axes"] = numeric
    trimmed["letter_axes"] = letter
    trimmed["numeric_labels"] = _pick_by_index(detection.get("numeric_labels") or [], x_indices)
    trimmed["letter_labels"] = _pick_by_index(detection.get("letter_labels") or [], y_indices)
    trimmed["numeric_label_states"] = _pick_by_index(
        detection.get("numeric_label_states") or [], x_indices
    )
    trimmed["letter_label_states"] = _pick_by_index(
        detection.get("letter_label_states") or [], y_indices
    )
    trimmed["alignment"] = {
        "kind": "subset",
        "numeric_indices": list(x_indices),
        "letter_indices": list(y_indices),
    }
    trimmed["recognition_basis"] = {
        **dict(detection.get("recognition_basis") or {}),
        "assembly": "subset_spacing_alignment",
    }
    return trimmed


def assemble_extracted_axes(
    detections: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """单页识别与跨页开间对账，不把跨页当成单页阶梯的最后一级。"""

    if not detections:
        return {
            "status": "unresolved",
            "reference": None,
            "consensus": {"status": "unavailable", "reason": "no_pages"},
            "views": {},
        }
    return merge_local_and_consensus(detections)


def preview_geometry(
    observation: Mapping[str, Any],
    *,
    sheet: Mapping[str, Any] | None = None,
) -> list[Any]:
    """给效果展示器：每条已提取轴线一段世界坐标线段。不交轴号、不交泡。"""

    from cdm_ir.spatial.axis_geometry import is_point
    from cdm_ir.spatial.preview_geometry import PreviewSegment

    del sheet
    shapes: list[Any] = []
    for family, role in (("numeric", "numeric"), ("letter", "letter")):
        for axis in observation.get(f"{family}_axes") or ():
            if not isinstance(axis, Mapping):
                continue
            start = axis.get("start")
            end = axis.get("end")
            if not (is_point(start) and is_point(end)):
                continue
            shapes.append(
                PreviewSegment(
                    start=(float(start[0]), float(start[1])),
                    end=(float(end[0]), float(end[1])),
                    role=role,
                )
            )
    return shapes


def load_axis_observations(output_dir: str | Path) -> list[dict[str, Any]]:
    path = Path(output_dir).expanduser().resolve() / "observations.jsonl"
    return _read_jsonl(path)


def run_project_axis_extraction(
    *,
    documents_dir: str | Path,
    cad_ir_root: str | Path,
    output_dir: str | Path,
    facts_root: str | Path | None = None,
    dimension_extraction_dir: str | Path | None = None,
    project_root: str | Path | None = None,
) -> dict[str, Any]:
    """Run the axis extractor for every sheet and write a standalone package."""

    from cdm_ir.documents.contexts import load_sheet_contexts
    from cdm_ir.documents.partition import first_existing_raw_libredwg
    from cdm_ir.evidence.compat import (
        consumed_presenter_fingerprint,
        project_root_from_output_dir,
        stamp_page_contract,
        try_open_presenter,
        try_sheet,
        write_artifact_manifest,
    )

    skip = component_write_escape(Path(output_dir).expanduser(), project_root)
    if skip is not None:
        return skip
    documents_path = Path(documents_dir).expanduser().resolve()
    cad_ir_path = Path(cad_ir_root).expanduser().resolve()
    destination = Path(output_dir).expanduser().resolve()
    destination.mkdir(parents=True, exist_ok=True)

    revision_key = _revision_key(facts_root, documents_path, cad_ir_path)
    contexts = load_sheet_contexts(documents_path)
    facts = load_cad_facts(cad_ir_path)
    objects = facts.objects
    occurrences = facts.occurrences
    geometries = facts.geometries
    transforms = facts.transforms
    objects_by_ref = facts.objects_by_ref
    raw_path = first_existing_raw_libredwg(facts_root, cad_ir_path)
    tch_cache = TchLabelCache(raw_path)
    project_root = project_root_from_output_dir(destination)
    presenter = try_open_presenter(project_root)

    observations: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for context in contexts:
        drawing = str(context.get("drawing_number") or "")
        reason = sheet_skip_reason(context)
        if reason is not None:
            skipped.append(
                {
                    "drawing_number": drawing,
                    "reason": reason,
                    "view_type": context.get("view_type"),
                    "original_title": context.get("original_title"),
                    "classification": (
                        "not_a_plan"
                        if reason in {"skipped_detail", "skipped_elevation"}
                        else reason
                    ),
                }
            )
            continue
        detection = extract_sheet_axes(
            context,
            revision_key=revision_key,
            objects=objects,
            objects_by_ref=objects_by_ref,
            occurrences=occurrences,
            geometries=geometries,
            transforms=transforms,
            tch_cache=tch_cache,
            presenter_sheet=try_sheet(presenter, drawing),
        )
        if detection is None:
            skipped.append(
                {
                    "drawing_number": drawing,
                    "reason": "extractor_returned_none",
                    "view_type": context.get("view_type"),
                }
            )
            continue
        observations.append(
            stamp_page_contract(
                detection,
                drawing_number=drawing,
                revision_key=revision_key,
                members=list(detection.get("numeric_axes") or ())
                + list(detection.get("letter_axes") or ()),
                schema_id="cdm.axis_family/1.0.0",
            )
        )

    assembly = assemble_extracted_axes(observations)
    compact = [
        {
            "drawing_number": item.get("drawing_number"),
            "status": item.get("status"),
            "method": (item.get("recognition_basis") or {}).get("method"),
            "numeric_count": len(item.get("numeric_axes") or []),
            "letter_count": len(item.get("letter_axes") or []),
            "observed_label_count": item.get("observed_label_count") or 0,
            "numeric_labels": item.get("numeric_labels") or [],
            "letter_labels": item.get("letter_labels") or [],
            "numeric_label_states": item.get("numeric_label_states") or [],
            "letter_label_states": item.get("letter_label_states") or [],
            "alignment": assembly.get("views", {}).get(page_key(item), {}),
        }
        for item in observations
    ]
    manifest = {
        "schema_version": "0.1.0",
        "package_kind": "cdm-ir-axis-extractor",
        "revision_key": revision_key,
        "summary": {
            "sheet_context_count": len(contexts),
            "observation_count": len(observations),
            "skipped_count": len(skipped),
            "assembly": {
                "status": assembly.get("status"),
                "reference": assembly.get("reference"),
                "consensus": assembly.get("consensus"),
                "resolved_view_count": assembly.get("resolved_view_count"),
            },
        },
        "sheets": compact,
        "skipped": skipped,
        "view_solutions": assembly.get("views") or {},
    }
    writable_assembly = {
        key: value for key, value in assembly.items() if key != "aligned"
    }
    dimension_report = apply_dimension_corroboration(
        writable_assembly,
        load_dimension_assembly(dimension_extraction_dir),
    )
    manifest["summary"]["dimension_corroboration"] = {
        "status": dimension_report.get("status"),
        "matched_count": dimension_report.get("matched_count"),
        "source": (dimension_report.get("basis") or {}).get("method"),
    }
    _write_jsonl(destination / "observations.jsonl", observations)
    _write_json(destination / "assembly.json", writable_assembly)
    _write_json(destination / "consensus.json", assembly.get("consensus") or {})
    consumed = {}
    if project_root is not None:
        consumed.update(consumed_presenter_fingerprint(project_root))
    write_artifact_manifest(
        destination / "manifest.json",
        extractor_id="axis_extractor",
        schema_ids=["cdm.axis_family/1.0.0"],
        artifact_path=destination / "observations.jsonl",
        consumed=consumed,
        extra=manifest,
    )
    return manifest


def _families_from_lines(
    context: Mapping[str, Any],
    lines: Sequence[Mapping[str, Any]],
    labels: Sequence[Mapping[str, Any]],
    circles: Sequence[Mapping[str, Any]],
    *,
    view_bbox: tuple[float, float, float, float],
    cluster: bool,
) -> dict[str, Any] | None:
    if len(lines) < 3:
        return None
    pair = orthogonal_families(list(lines))
    if pair is None:
        return None
    first, second = pair
    first = deduplicate_family(first, view_bbox)
    second = deduplicate_family(second, view_bbox)
    first = _drop_short_family_members(first)
    second = _drop_short_family_members(second)

    # 先问轴号圈，再谈几何收束。开间聚类是图层名失效时的保底，
    # 它不该在读号之前就把带号的轴当孤立线丢掉。
    scale = parse_sheet_scale(context)
    first_bubbles = pair_axis_bubbles(
        first, circles, labels, view_bbox=view_bbox, scale=scale
    )
    second_bubbles = pair_axis_bubbles(
        second, circles, labels, view_bbox=view_bbox, scale=scale
    )
    if cluster:
        first = _keep_compact_family(first, scale=scale, keep=first_bubbles)
        second = _keep_compact_family(second, scale=scale, keep=second_bubbles)
    if len(first) < 2 or len(second) < 2:
        return _unassigned_observation(context, first, second, view_bbox)

    first_labels = match_axis_labels(first, labels, view_bbox)
    second_labels = match_axis_labels(second, labels, view_bbox)
    # 圈里读出来的号比近旁文字可信：先按它分族，读不到才退回近旁文字。
    first_labels = _bubble_first_labels(first, first_bubbles, first_labels)
    second_labels = _bubble_first_labels(second, second_bubbles, second_labels)
    first_numeric = sum(
        1 for value in first_labels.values() if _label_family(value) == "numeric"
    )
    second_numeric = sum(
        1 for value in second_labels.values() if _label_family(value) == "numeric"
    )
    first_letter = sum(
        1 for value in first_labels.values() if _label_family(value) == "letter"
    )
    second_letter = sum(
        1 for value in second_labels.values() if _label_family(value) == "letter"
    )
    if first_numeric + second_letter > second_numeric + first_letter:
        numeric, letter = first, second
        numeric_observed, letter_observed = first_labels, second_labels
        family_basis = "nearby_axis_label_text"
    elif second_numeric + first_letter > first_numeric + second_letter:
        numeric, letter = second, first
        numeric_observed, letter_observed = second_labels, first_labels
        family_basis = "nearby_axis_label_text"
    elif len(first) >= len(second):
        numeric, letter = first, second
        numeric_observed, letter_observed = first_labels, second_labels
        family_basis = "axis_count_and_stable_spatial_order"
    else:
        numeric, letter = second, first
        numeric_observed, letter_observed = second_labels, first_labels
        family_basis = "axis_count_and_stable_spatial_order"

    numeric = order_family(numeric, "numeric", numeric_observed)
    letter = order_family(letter, "letter", letter_observed)
    numeric_labels = [None] * len(numeric)
    letter_labels = [None] * len(letter)
    numeric_states = empty_states(len(numeric))
    letter_states = empty_states(len(letter))

    numeric_bubbles = pair_axis_bubbles(
        numeric, circles, labels, view_bbox=view_bbox, scale=scale, family="numeric"
    )
    letter_bubbles = pair_axis_bubbles(
        letter, circles, labels, view_bbox=view_bbox, scale=scale, family="letter"
    )
    apply_label_map(numeric, numeric_labels, numeric_states, numeric_bubbles, EVIDENCED_FEATURE)
    apply_label_map(letter, letter_labels, letter_states, letter_bubbles, EVIDENCED_FEATURE)
    numeric, numeric_labels, numeric_states = _retain_bubble_backed_family(
        numeric, numeric_labels, numeric_states
    )
    letter, letter_labels, letter_states = _retain_bubble_backed_family(
        letter, letter_labels, letter_states
    )
    if len(numeric) < 2 or len(letter) < 2:
        return _unassigned_observation(context, numeric, letter, view_bbox)

    evidence_refs = [
        item["geometry_ref"]["source_record_id"]
        for item in (*numeric, *letter)
    ]
    for payload in (*numeric_bubbles.values(), *letter_bubbles.values()):
        if isinstance(payload, Mapping):
            evidence_refs.extend(
                ref
                for ref in (payload.get("circle_ref"), payload.get("text_ref"))
                if ref
            )
    return {
        "drawing_number": str(context["drawing_number"]),
        "view_ref": str(context.get("view_id") or ""),
        "numeric_axes": numeric,
        "letter_axes": letter,
        "numeric_labels": numeric_labels,
        "letter_labels": letter_labels,
        "numeric_label_states": numeric_states,
        "letter_label_states": letter_states,
        "numeric_label_refs": _label_refs(numeric, numeric_bubbles),
        "letter_label_refs": _label_refs(letter, letter_bubbles),
        "observed_label_count": sum(
            value is not None for value in (*numeric_labels, *letter_labels)
        ),
        "evidence_refs": list(dict.fromkeys(evidence_refs)),
        "view_bbox": list(view_bbox),
        "status": "families_formed",
        "recognition_basis": {
            "family_assignment": family_basis,
            "fixed_handle_seed_used": False,
            "bbox_line_fallback_count": sum(
                item["geometry_ref"]["endpoint_basis"] == "occurrence_bbox_fallback"
                for item in (*numeric, *letter)
            ),
            "detail_layer_excluded": True,
            "axis_bubble_count": sum(
                1 for value in (*numeric_labels, *letter_labels) if value
            ),
            "center_linetype_bonus": any(
                item.get("linetype_center") for item in (*numeric, *letter)
            ),
        },
        }


def _attach_symbol_evidence(
    detection: dict[str, Any],
    *,
    context: Mapping[str, Any],
    revision_key: str,
    objects: Sequence[Mapping[str, Any]],
    objects_by_ref: Mapping[str, Mapping[str, Any]],
    occurrences: Sequence[Mapping[str, Any]],
    geometries: Mapping[str, Mapping[str, Any]],
    circles: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """轴网包装 INSERT、索引圈、天正泡/索引定义：补 source-record，不改轴族。"""

    scale = parse_sheet_scale(context)
    view_bbox = _require_bbox(detection.get("view_bbox") or context.get("bbox"))
    evidence = list(detection.get("evidence_refs") or [])
    for axis in (*(detection.get("numeric_axes") or ()), *(detection.get("letter_axes") or ())):
        occurrence_id = str((axis.get("geometry_ref") or {}).get("occurrence_id") or "")
        evidence.extend(overlay_insert_source_refs(occurrence_id, revision_key))
    paired_refs = [str(ref) for ref in evidence if ref]
    index_circles: list[dict[str, Any]] = []
    if view_bbox is not None:
        symbol_texts = collect_view_symbol_texts(
            view_bbox,
            occurrences,
            objects_by_ref,
            revision_key,
        )
        index_circles = collect_index_circles(
            circles,
            symbol_texts,
            paired_circle_refs=paired_refs,
            scale=scale,
        )
    for item in index_circles:
        if item.get("source_record_id"):
            evidence.append(str(item["source_record_id"]))
        evidence.extend(str(ref) for ref in item.get("text_refs") or [] if ref)
    evidence.extend(collect_symbol_template_refs(objects, geometries, revision_key=revision_key))
    detection["index_circles"] = index_circles
    detection["evidence_refs"] = list(dict.fromkeys(evidence))
    basis = dict(detection.get("recognition_basis") or {})
    basis["index_circle_count"] = len(index_circles)
    detection["recognition_basis"] = basis
    return detection


def _retain_bubble_backed_family(
    lines: Sequence[Mapping[str, Any]],
    labels: Sequence[str | None],
    states: Sequence[str | None],
) -> tuple[list[dict[str, Any]], list[str | None], list[str | None]]:
    """有泡的轴留下；无泡的线丢掉。同号两根只留更长的那根（并排平面等长则都留）。

    这道门没有例外。此前一页配不上任何一个圈时会整族放行，等于把「一个轴号
    都没读到」当成「这些线都是轴」，下游再按空间顺序给它们编号——厂廊梁板柱
    那页图上一个轴号圈都没有，就是这么吐出 A..N 和 1..5 十九根轴的。
    """

    items = [
        (dict(line), label, state)
        for line, label, state in zip(lines, labels, states)
        if label
    ]
    by_value: dict[str, list[int]] = {}
    for index, (_, label, _) in enumerate(items):
        if label:
            by_value.setdefault(str(label), []).append(index)
    drop: set[int] = set()
    for indexes in by_value.values():
        if len(indexes) < 2:
            continue
        longest = max(float(items[index][0]["length"]) for index in indexes)
        for index in indexes:
            if float(items[index][0]["length"]) < 0.8 * longest:
                drop.add(index)
    kept = [item for index, item in enumerate(items) if index not in drop]
    if len(kept) < 2:
        kept = items
    return (
        [item[0] for item in kept],
        [item[1] for item in kept],
        [item[2] for item in kept],
    )


def _drop_short_family_members(
    lines: Sequence[Mapping[str, Any]],
    *,
    ratio: float = 0.35,
) -> list[dict[str, Any]]:
    items = [dict(item) for item in lines]
    if len(items) < 2:
        return items
    longest = max(float(item["length"]) for item in items)
    if longest <= 0:
        return items
    return [item for item in items if float(item["length"]) >= ratio * longest]


def _keep_compact_family(
    lines: Sequence[Mapping[str, Any]],
    *,
    scale: float = DEFAULT_SHEET_SCALE,
    keep: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """开间聚类。带轴号圈的轴不参与筛选——图上写着号的线不是孤立线。"""

    if len(lines) < 2:
        return [dict(item) for item in lines]
    min_bay, max_bay = world_bay_window(scale)
    positions = [float(item["cluster_position"]) for item in lines]
    kept = compact_position_cluster(positions, min_bay=min_bay, max_bay=max_bay)
    bubbled = set(keep or ())
    result = []
    for item in lines:
        position = float(item["cluster_position"])
        if str(item["geometry_ref"]["occurrence_id"]) in bubbled:
            result.append(dict(item))
            continue
        if any(abs(position - value) <= 1.0 for value in kept):
            result.append(dict(item))
    return result


def _label_refs(
    lines: Sequence[Mapping[str, Any]],
    bubbles: Mapping[str, Any],
) -> list[dict[str, Any] | None]:
    """每根轴一格：这个名字是从哪个圈、哪段圈内文字读出来的。

    没配上圈的轴留 None——下游据此区分「读出来的名」和「数出来的名」，
    这两者在事实里长得一样，只有引用能分开。
    """

    result: list[dict[str, Any] | None] = []
    for line in lines:
        payload = bubbles.get(str(line["geometry_ref"]["occurrence_id"]))
        if not isinstance(payload, Mapping):
            result.append(None)
            continue
        entry = {
            key: payload.get(key)
            for key in ("circle_ref", "text_ref", "kind")
            if payload.get(key)
        }
        result.append(entry or None)
    return result


def _bubble_first_labels(
    lines: Sequence[Mapping[str, Any]],
    bubbles: Mapping[str, Any],
    nearby: Mapping[str, str],
) -> dict[str, str]:
    """圈里读到的号覆盖近旁文字；两者都没有的轴不进这张表。"""

    result = {key: str(value) for key, value in nearby.items()}
    for line in lines:
        key = str(line["geometry_ref"]["occurrence_id"])
        payload = bubbles.get(key)
        if payload is None:
            continue
        value = payload.get("value") if isinstance(payload, Mapping) else payload
        if value:
            result[key] = str(value)
    return result


def _align_observed_subset(
    reference: Sequence[float],
    observed: Sequence[float],
    *,
    tolerance: float,
) -> list[int] | None:
    ref_gaps = [
        reference[index + 1] - reference[index]
        for index in range(len(reference) - 1)
    ]
    for start in range(len(reference) - len(observed) + 1):
        matched: list[int] = []
        ok = True
        matched.append(0)
        for step in range(len(observed) - 1):
            expected_gap = ref_gaps[start + step]
            actual_gap = observed[step + 1] - observed[step]
            if abs(actual_gap - expected_gap) > tolerance:
                ok = False
                break
            matched.append(step + 1)
        if ok:
            return matched
    return None


def _empty_observation(context: Mapping[str, Any], *, method: str) -> dict[str, Any]:
    return {
        "drawing_number": str(context.get("drawing_number") or ""),
        "view_ref": str(context.get("view_id") or ""),
        "numeric_axes": [],
        "letter_axes": [],
        "numeric_labels": [],
        "letter_labels": [],
        "numeric_label_states": [],
        "letter_label_states": [],
        "numeric_label_refs": [],
        "letter_label_refs": [],
        "observed_label_count": 0,
        "evidence_refs": [],
        "view_bbox": list(context.get("bbox") or []),
        "status": "empty",
        "recognition_basis": {
            "method": method,
            "through_frame_ratio_used": False,
        },
    }


def _unassigned_observation(
    context: Mapping[str, Any],
    first: Sequence[Mapping[str, Any]],
    second: Sequence[Mapping[str, Any]],
    view_bbox: tuple[float, float, float, float],
) -> dict[str, Any]:
    longer, shorter = (first, second) if len(first) >= len(second) else (second, first)
    return {
        "drawing_number": str(context["drawing_number"]),
        "view_ref": str(context.get("view_id") or ""),
        "numeric_axes": list(longer),
        "letter_axes": list(shorter),
        "numeric_labels": [None] * len(longer),
        "letter_labels": [None] * len(shorter),
        "numeric_label_states": empty_states(len(longer)),
        "letter_label_states": empty_states(len(shorter)),
        "numeric_label_refs": [None] * len(longer),
        "letter_label_refs": [None] * len(shorter),
        "observed_label_count": 0,
        "evidence_refs": [
            item["geometry_ref"]["source_record_id"]
            for item in (*longer, *shorter)
        ],
        "view_bbox": list(view_bbox),
        "status": "partial",
        "recognition_basis": {
            "method": "partial_family",
            "through_frame_ratio_used": False,
        },
    }


def _require_bbox(value: Any) -> tuple[float, float, float, float] | None:
    from cdm_ir.spatial.axis_geometry import bbox

    return bbox(value)


def _project(point: Sequence[float], axis: Sequence[float]) -> float:
    from cdm_ir.spatial.axis_geometry import dot

    return dot(point, axis)


def _pick_by_index(values: Sequence[Any], indices: Sequence[int]) -> list[Any]:
    return [values[index] if index < len(values) else None for index in indices]


def _label_family(value: str) -> str | None:
    from cdm_ir.spatial.axis_geometry import classify_axis_label

    classified = classify_axis_label(value)
    return classified[1] if classified else None


