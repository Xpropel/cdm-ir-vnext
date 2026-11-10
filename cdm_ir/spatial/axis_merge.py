"""单页识别与跨页开间对账。两条路并列，跨页不是单页阶梯的最后一级。

单页成族：本页轴和号保留，跨页只验证并给格子/平移。
单页不成族：跨页对得上才补；对不上或跨页未启用，就是没有轴网。
跨页至少要攒满 4 页抽出过轴族的图才能用。
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from cdm_ir.spatial.axis_consensus import (
    apply_locked_transform,
    fit_page_to_reference,
    lock_cross_sheet_grid,
)
from cdm_ir.spatial.axis_geometry import page_key, swap_axis_families
from cdm_ir.spatial.axis_labels import (
    collect_slot_labels,
    propagate_cross_sheet_labels,
    recount_labels,
    write_back_aligned_labels,
)


MIN_CONSENSUS_PAGES = 4


def page_has_local_grid(detection: Mapping[str, Any] | None) -> bool:
    if not detection:
        return False
    return (
        len(detection.get("numeric_axes") or []) >= 2
        and len(detection.get("letter_axes") or []) >= 2
    )


def usable_local_grids(detections: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [dict(item) for item in detections if page_has_local_grid(item)]


def run_cross_sheet_consensus(
    detections: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """第二条路。不够 4 页成族结果时整段关闭。"""

    usable = usable_local_grids(detections)
    distinct_keys = len({page_key(item) for item in usable})
    empty = {
        "status": "unavailable",
        "reason": "insufficient_pages",
        "usable_page_count": len(usable),
        "distinct_page_key_count": distinct_keys,
        "reference": None,
        "reference_x": [],
        "reference_y": [],
        "aligned": {},
        "fits": {},
    }
    if len(usable) < MIN_CONSENSUS_PAGES:
        return empty
    lock = lock_cross_sheet_grid(usable)
    support = len(lock.get("aligned") or {})
    if lock.get("status") != "resolved" or support < MIN_CONSENSUS_PAGES:
        # Fewer keys than pages means pages overwrote each other in the fit map,
        # so the support count says nothing about how well the grid actually fits.
        reason = lock.get("reason") or "insufficient_supporting_pages"
        if distinct_keys < len(usable):
            reason = "page_identity_collapsed"
        return {
            **empty,
            "reason": reason,
            "usable_page_count": len(usable),
            "distinct_page_key_count": distinct_keys,
            "supporting_view_count": support,
        }
    lock = dict(lock)
    lock["usable_page_count"] = len(usable)
    lock["distinct_page_key_count"] = distinct_keys
    return lock


def attach_local_slot_map(
    local: Mapping[str, Any],
    fit: Mapping[str, Any],
) -> dict[str, Any]:
    """把跨页格子标到本页轴上，不裁掉本页多画的线。"""

    page = dict(local)
    if fit.get("swapped"):
        page = swap_axis_families(page)
    aligned = fit.get("detection") or {}
    alignment = dict(aligned.get("alignment") or {})
    numeric_map: list[int | None] = [None] * len(page.get("numeric_axes") or [])
    letter_map: list[int | None] = [None] * len(page.get("letter_axes") or [])
    for ref, obs in zip(
        alignment.get("numeric_ref_indices") or [],
        alignment.get("numeric_obs_indices") or [],
    ):
        if isinstance(obs, int) and 0 <= obs < len(numeric_map):
            numeric_map[obs] = ref
    for ref, obs in zip(
        alignment.get("letter_ref_indices") or [],
        alignment.get("letter_obs_indices") or [],
    ):
        if isinstance(obs, int) and 0 <= obs < len(letter_map):
            letter_map[obs] = ref
    page["alignment"] = {
        **alignment,
        "numeric_ref_indices": numeric_map,
        "letter_ref_indices": letter_map,
    }
    basis = dict(page.get("recognition_basis") or {})
    basis["cross_sheet"] = "corroboration"
    page["recognition_basis"] = basis
    return page


def merge_local_and_consensus(
    detections: Sequence[Mapping[str, Any]],
    *,
    unit_status: str = "provisional",
    unit_basis: str = "axis_extractor_standalone",
    grid_ref: str = "grid-system:standalone",
) -> dict[str, Any]:
    """对账：单页为主，跨页验证或补洞；两条都定不了就是没有轴网。"""

    consensus = run_cross_sheet_consensus(detections)
    consensus_on = consensus.get("status") == "resolved"
    reference_x = list(consensus.get("reference_x") or [])
    reference_y = list(consensus.get("reference_y") or [])
    fits = consensus.get("fits") or {}
    aligned_fits = consensus.get("aligned") or {}

    views: dict[str, Any] = {}
    merged: dict[str, dict[str, Any]] = {}
    for detection in detections:
        drawing = page_key(detection)
        local_ok = page_has_local_grid(detection)
        fit = aligned_fits.get(drawing) if consensus_on else None
        fit_meta = fits.get(drawing) if consensus_on else None
        if consensus_on and fit is None and not local_ok:
            attempted = fit_page_to_reference(detection, reference_x, reference_y)
            if attempted is not None:
                fit = attempted["detection"]
                fit_meta = attempted

        if local_ok and fit is not None and fit_meta is not None:
            page = attach_local_slot_map(detection, {"detection": fit, **fit_meta})
            placed = apply_locked_transform(
                fit,
                reference_x,
                reference_y,
                unit_status=unit_status,
                unit_basis=unit_basis,
                grid_ref=grid_ref,
            )
            if placed is None:
                views[drawing] = _local_view(page, role="corroboration_unplaced")
                merged[drawing] = page
                continue
            alignment = page.get("alignment") or {}
            page["view_transform"] = placed["transform"]
            merged[drawing] = page
            views[drawing] = _placed_view(
                page,
                placed,
                status=(
                    "resolved_subset"
                    if alignment.get("kind") in {"subset", "superset"}
                    else "resolved"
                ),
                role="corroboration",
            )
            continue

        if local_ok:
            page = dict(detection)
            basis = dict(page.get("recognition_basis") or {})
            basis["cross_sheet"] = "off" if not consensus_on else "unmatched"
            page["recognition_basis"] = basis
            merged[drawing] = page
            views[drawing] = _local_view(
                page,
                role="off" if not consensus_on else "unmatched",
            )
            continue

        if fit is not None:
            page = dict(fit)
            basis = dict(page.get("recognition_basis") or {})
            basis["cross_sheet"] = "fallback"
            page["recognition_basis"] = basis
            placed = apply_locked_transform(
                page,
                reference_x,
                reference_y,
                unit_status=unit_status,
                unit_basis=unit_basis,
                grid_ref=grid_ref,
            )
            if placed is None:
                views[drawing] = {
                    "status": "no_grid",
                    "reason": "both_paths_failed",
                    "method": (detection.get("recognition_basis") or {}).get("method"),
                    "numeric_count": len(detection.get("numeric_axes") or []),
                    "letter_count": len(detection.get("letter_axes") or []),
                }
                continue
            page["view_transform"] = placed["transform"]
            merged[drawing] = page
            views[drawing] = _placed_view(
                page,
                placed,
                status="resolved_inherited",
                role="fallback",
            )
            continue

        views[drawing] = {
            "status": "no_grid",
            "reason": (
                "both_paths_failed"
                if consensus_on
                else "local_failed_and_consensus_unavailable"
            ),
            "method": (detection.get("recognition_basis") or {}).get("method"),
            "numeric_count": len(detection.get("numeric_axes") or []),
            "letter_count": len(detection.get("letter_axes") or []),
        }

    if consensus_on and merged:
        donor = collect_slot_labels(
            list(merged.values()),
            numeric_slots=len(reference_x),
            letter_slots=len(reference_y),
        )
        originals = {page_key(item): item for item in detections}
        for drawing, page in merged.items():
            propagate_cross_sheet_labels(donor, page)
            original = originals.get(drawing)
            if original is not None:
                if page_has_local_grid(original) and page_has_local_grid(page):
                    original["numeric_labels"] = list(page.get("numeric_labels") or [])
                    original["letter_labels"] = list(page.get("letter_labels") or [])
                    original["numeric_label_states"] = list(
                        page.get("numeric_label_states") or []
                    )
                    original["letter_label_states"] = list(
                        page.get("letter_label_states") or []
                    )
                    recount_labels(original)
                else:
                    write_back_aligned_labels(original, page)
            views[drawing]["observed_label_count"] = page.get("observed_label_count") or 0
            views[drawing]["numeric_labels"] = list(page.get("numeric_labels") or [])
            views[drawing]["letter_labels"] = list(page.get("letter_labels") or [])
            views[drawing]["numeric_ref_indices"] = [
                slot
                for slot in (page.get("alignment") or {}).get("numeric_ref_indices") or []
                if slot is not None
            ]
            views[drawing]["letter_ref_indices"] = [
                slot
                for slot in (page.get("alignment") or {}).get("letter_ref_indices") or []
                if slot is not None
            ]

    resolved = sum(1 for view in views.values() if not str(view.get("status") or "").startswith("no_"))
    return {
        "status": "resolved" if resolved else "unresolved",
        "reference": consensus.get("reference") if consensus_on else None,
        "consensus": {
            key: value
            for key, value in consensus.items()
            if key != "aligned"
        },
        "resolved_view_count": resolved,
        "views": views,
        "aligned": merged,
    }


def _local_view(page: Mapping[str, Any], *, role: str) -> dict[str, Any]:
    return {
        "status": "resolved_local",
        "role": role,
        "method": (page.get("recognition_basis") or {}).get("method"),
        "alignment": None,
        "numeric_count": len(page.get("numeric_axes") or []),
        "letter_count": len(page.get("letter_axes") or []),
        "numeric_labels": list(page.get("numeric_labels") or []),
        "letter_labels": list(page.get("letter_labels") or []),
        "observed_label_count": page.get("observed_label_count") or 0,
        "tx": None,
        "ty": None,
        "scale": None,
    }


def _placed_view(
    page: Mapping[str, Any],
    placed: Mapping[str, Any],
    *,
    status: str,
    role: str,
) -> dict[str, Any]:
    matrix = placed["transform"].get("matrix_4x4") or []
    alignment = page.get("alignment") or {}
    return {
        "status": status,
        "role": role,
        "method": (page.get("recognition_basis") or {}).get("method"),
        "alignment": alignment.get("kind"),
        "numeric_count": len(page.get("numeric_axes") or []),
        "letter_count": len(page.get("letter_axes") or []),
        "numeric_ref_indices": [
            slot
            for slot in alignment.get("numeric_ref_indices") or []
            if slot is not None
        ],
        "letter_ref_indices": [
            slot
            for slot in alignment.get("letter_ref_indices") or []
            if slot is not None
        ],
        "tx": matrix[0][3] if len(matrix) > 0 else None,
        "ty": matrix[1][3] if len(matrix) > 1 else None,
        "scale": placed["scale"],
    }
