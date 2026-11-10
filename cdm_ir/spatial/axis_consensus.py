"""跨页开间对账：同一 DWG 各平面是同一套开间的纸空间平移。

不按「几根×几根出现最多」投票。每页都可以当模板，谁的开间序列
能解释最多页（允许多线/少线），谁就是这栋楼的轴网。
这是与单页识别并列的第二条路，不是单页阶梯的最后一级。
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from cdm_ir.spatial.axis_geometry import (
    affine_transform,
    family_positions,
    page_key,
    shared_scale,
    swap_axis_families,
    view_basis,
)


POSITION_MATCH_TOL_MM = 200.0
STRUCTURAL_BAY_MIN_MM = 1500.0
STRUCTURAL_BAY_MAX_MM = 12000.0


def match_translated_positions(
    reference: Sequence[float],
    observed: Sequence[float],
    *,
    tolerance: float = POSITION_MATCH_TOL_MM,
) -> list[int | None] | None:
    """把 observed 嵌进 reference 的平移。返回与 reference 等长的 observed 下标。

    本页可以多线（多余下标不出现）或少线（对应格为 None）。
    接受：模板全中，或本页全中且至少 2 根。只试正向——族内已按位置增大排序，
    反向会把等间距轴网左右翻转。
    """

    if len(reference) < 2 or len(observed) < 2:
        return None
    ref = [float(value) for value in reference]
    obs = [float(value) for value in observed]
    best: tuple[int, int, list[int | None]] | None = None
    for ref_anchor in ref:
        for obs_index, obs_anchor in enumerate(obs):
            shift = obs_anchor - ref_anchor
            used: set[int] = set()
            mapping: list[int | None] = []
            hits = 0
            for value in ref:
                target = value + shift
                nearest: tuple[float, int] | None = None
                for index, candidate in enumerate(obs):
                    if index in used:
                        continue
                    error = abs(candidate - target)
                    if error <= tolerance and (nearest is None or error < nearest[0]):
                        nearest = (error, index)
                if nearest is None:
                    mapping.append(None)
                    continue
                used.add(nearest[1])
                mapping.append(nearest[1])
                hits += 1
            if hits < 2:
                continue
            all_ref = hits == len(ref)
            all_obs = len(used) == len(obs)
            if not (all_ref or all_obs):
                continue
            score = (hits, 1 if all_ref else 0)
            if best is None or score > best[:2]:
                best = (score[0], score[1], mapping)
    return None if best is None else best[2]


def lock_cross_sheet_grid(
    detections: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """用开间平移共识锁出共享轴网，不按 n×m 投票。"""

    usable = [
        dict(item)
        for item in detections
        if len(item.get("numeric_axes") or []) >= 2
        and len(item.get("letter_axes") or []) >= 2
    ]
    empty = {
        "status": "unresolved",
        "reason": "no_usable_pages",
        "reference": None,
        "reference_x": [],
        "reference_y": [],
        "aligned": {},
        "fits": {},
    }
    if not usable:
        return empty

    ranked: list[tuple[Any, ...]] = []
    for candidate in usable:
        for swapped in (False, True):
            template = swap_axis_families(candidate) if swapped else candidate
            raw_x = family_positions(template.get("numeric_axes") or [])
            raw_y = family_positions(template.get("letter_axes") or [])
            if len(raw_x) < 2 or len(raw_y) < 2:
                continue
            reference_x = [value - raw_x[0] for value in raw_x]
            reference_y = [value - raw_y[0] for value in raw_y]
            fits: dict[str, dict[str, Any]] = {}
            x_hits = [0] * len(reference_x)
            y_hits = [0] * len(reference_y)
            for other in usable:
                fit = fit_page_to_reference(other, reference_x, reference_y)
                if fit is None:
                    continue
                fits[page_key(other)] = fit
                for index in fit["numeric_ref_indices"]:
                    x_hits[index] += 1
                for index in fit["letter_ref_indices"]:
                    y_hits[index] += 1
            support = len(fits)
            if support < 1:
                continue
            majority = max(2, (support + 1) // 2)
            corroborated = sum(1 for hit in (*x_hits, *y_hits) if hit >= majority)
            ranked.append(
                (
                    (
                        support,
                        corroborated,
                        len(reference_x) + len(reference_y),
                        int(template.get("observed_label_count") or 0),
                        page_key(template),
                    ),
                    template,
                    reference_x,
                    reference_y,
                    x_hits,
                    y_hits,
                    majority,
                )
            )
    if not ranked:
        return empty
    ranked.sort(key=lambda item: item[0], reverse=True)
    _score, template, reference_x, reference_y, x_hits, y_hits, majority = ranked[0]
    keep_x = _keep_structural_slots(reference_x, x_hits, majority)
    keep_y = _keep_structural_slots(reference_y, y_hits, majority)
    if keep_x != list(range(len(reference_x))) or keep_y != list(range(len(reference_y))):
        reference_x = [reference_x[index] for index in keep_x]
        reference_y = [reference_y[index] for index in keep_y]
        if reference_x:
            origin_x = reference_x[0]
            reference_x = [value - origin_x for value in reference_x]
        if reference_y:
            origin_y = reference_y[0]
            reference_y = [value - origin_y for value in reference_y]
    fits = {}
    for other in usable:
        fit = fit_page_to_reference(other, reference_x, reference_y)
        if fit is not None:
            fits[page_key(other)] = fit
    aligned = {
        drawing: fit["detection"]
        for drawing, fit in fits.items()
    }
    return {
        "status": "resolved",
        "reference": {
            "drawing_number": template.get("drawing_number"),
            "view_ref": template.get("view_ref"),
            "topology": {
                "numeric": len(reference_x),
                "letter": len(reference_y),
            },
            "method": "cross_sheet_spacing_consensus",
            "supporting_view_count": len(aligned),
        },
        "reference_x": reference_x,
        "reference_y": reference_y,
        "aligned": aligned,
        "fits": {
            drawing: {
                "kind": fit["kind"],
                "swapped": fit["swapped"],
                "numeric_ref_indices": fit["numeric_ref_indices"],
                "letter_ref_indices": fit["letter_ref_indices"],
            }
            for drawing, fit in fits.items()
        },
    }


def apply_locked_transform(
    aligned: Mapping[str, Any],
    reference_x: Sequence[float],
    reference_y: Sequence[float],
    *,
    unit_status: str = "provisional",
    unit_basis: str = "axis_extractor_standalone",
    grid_ref: str = "grid-system:standalone",
) -> dict[str, Any] | None:
    basis = view_basis(aligned)
    if basis is None:
        return None
    fit = aligned.get("alignment") or {}
    x_idx = [
        index
        for index in (
            fit.get("numeric_ref_indices")
            or range(len(aligned.get("numeric_axes") or []))
        )
        if isinstance(index, int)
    ]
    y_idx = [
        index
        for index in (
            fit.get("letter_ref_indices")
            or range(len(aligned.get("letter_axes") or []))
        )
        if isinstance(index, int)
    ]
    matched_x = [reference_x[index] for index in x_idx if index < len(reference_x)]
    matched_y = [reference_y[index] for index in y_idx if index < len(reference_y)]
    if len(matched_x) != len(basis["x_positions"]) or len(matched_y) != len(basis["y_positions"]):
        return None
    scale = shared_scale(matched_x, matched_y, basis["x_positions"], basis["y_positions"])
    if scale is None:
        return None
    transform = affine_transform(
        basis["origin"],
        basis["x_unit"],
        basis["y_unit"],
        scale,
        unit_status=unit_status,
        unit_basis=unit_basis,
        grid_ref=grid_ref,
        grid_origin=(matched_x[0], matched_y[0]),
    )
    if fit.get("kind") in {"subset", "superset"}:
        transform = dict(transform)
        transform["basis"] = "inherited_shared_grid_spacing_consensus"
    return {"scale": scale, "transform": transform}


def fit_page_to_reference(
    detection: Mapping[str, Any],
    reference_x: Sequence[float],
    reference_y: Sequence[float],
) -> dict[str, Any] | None:
    for swapped in (False, True):
        page = swap_axis_families(detection) if swapped else detection
        x_obs = family_positions(page.get("numeric_axes") or [])
        y_obs = family_positions(page.get("letter_axes") or [])
        x_map = match_translated_positions(reference_x, x_obs)
        y_map = match_translated_positions(reference_y, y_obs)
        if x_map is None or y_map is None:
            continue
        x_pairs = [(ref_i, obs_i) for ref_i, obs_i in enumerate(x_map) if obs_i is not None]
        y_pairs = [(ref_i, obs_i) for ref_i, obs_i in enumerate(y_map) if obs_i is not None]
        if len(x_pairs) < 2 or len(y_pairs) < 2:
            continue
        numeric = [page["numeric_axes"][obs_i] for _, obs_i in x_pairs]
        letter = [page["letter_axes"][obs_i] for _, obs_i in y_pairs]
        kind = "equal"
        if any(slot is None for slot in (*x_map, *y_map)):
            kind = "subset"
        elif len(x_pairs) < len(page["numeric_axes"]) or len(y_pairs) < len(page["letter_axes"]):
            kind = "superset"
        trimmed = dict(page)
        trimmed["numeric_axes"] = numeric
        trimmed["letter_axes"] = letter
        trimmed["numeric_labels"] = _pick(page.get("numeric_labels") or [], [obs for _, obs in x_pairs])
        trimmed["letter_labels"] = _pick(page.get("letter_labels") or [], [obs for _, obs in y_pairs])
        trimmed["numeric_label_states"] = _pick(
            page.get("numeric_label_states") or [], [obs for _, obs in x_pairs]
        )
        trimmed["letter_label_states"] = _pick(
            page.get("letter_label_states") or [], [obs for _, obs in y_pairs]
        )
        trimmed["alignment"] = {
            "kind": kind,
            "numeric_ref_indices": [ref for ref, _ in x_pairs],
            "letter_ref_indices": [ref for ref, _ in y_pairs],
            "numeric_obs_indices": [obs for _, obs in x_pairs],
            "letter_obs_indices": [obs for _, obs in y_pairs],
            "swapped": swapped,
        }
        basis = dict(page.get("recognition_basis") or {})
        basis["assembly"] = "cross_sheet_spacing_consensus"
        trimmed["recognition_basis"] = basis
        return {
            "detection": trimmed,
            "kind": kind,
            "swapped": swapped,
            "numeric_ref_indices": [ref for ref, _ in x_pairs],
            "letter_ref_indices": [ref for ref, _ in y_pairs],
        }
    return None


def geometry_for_slot(
    detections: Sequence[Mapping[str, Any]],
    family: str,
    slot: int,
) -> list[dict[str, Any]]:
    """Collect per-page axis geometry that landed on one shared-grid slot."""

    key = f"{family}_axes"
    index_key = f"{family}_ref_indices"
    refs: list[dict[str, Any]] = []
    for detection in detections:
        axes = detection.get(key) or []
        mapping = (detection.get("alignment") or {}).get(index_key)
        if mapping is None:
            if slot < len(axes):
                refs.append(axes[slot])
            continue
        for local, ref_index in enumerate(mapping):
            if ref_index == slot and local < len(axes):
                refs.append(axes[local])
                break
    return refs


def _keep_structural_slots(
    positions: Sequence[float],
    hits: Sequence[int],
    majority: int,
) -> list[int]:
    """丢掉远离开间核心的孤立线；1.5–12m 内的单页补轴保留。"""

    corroborated = [index for index, hit in enumerate(hits) if hit >= majority]
    if not corroborated:
        corroborated = [index for index, hit in enumerate(hits) if hit >= 2]
    kept: list[int] = []
    for index, position in enumerate(positions):
        if index in corroborated or hits[index] >= 2:
            kept.append(index)
            continue
        nearest = min(corroborated, key=lambda other: abs(positions[other] - position), default=None)
        if nearest is None:
            continue
        gap = abs(positions[nearest] - position)
        if STRUCTURAL_BAY_MIN_MM <= gap <= STRUCTURAL_BAY_MAX_MM:
            kept.append(index)
    return kept or list(range(len(positions)))


def _pick(values: Sequence[Any], indices: Sequence[int]) -> list[Any]:
    return [values[index] if index < len(values) else None for index in indices]
