"""本页轴号：TCH 直读、泡特征、跨页传号。装配器只消费结果，不再自己升号。"""

from __future__ import annotations

import math
from pathlib import Path
from statistics import median
from typing import Any, Mapping, Sequence

from cdm_ir.source.tch_axis import TchAxisLabelDecode, decode_axis_label_sets
from cdm_ir.source.tch_drawingindex import decode_drawing_index_symbols
from cdm_ir.spatial.axis_geometry import (
    ANGLE_TOLERANCE,
    LETTER_LABEL_RE,
    NUMERIC_LABEL_RE,
    bbox,
    classify_axis_label,
    dot,
    is_point,
    pad_bbox,
    point_in_bbox,
    source_record_id,
    unit,
    view_basis,
)


EVIDENCED_DIRECT = "evidenced_direct"
EVIDENCED_FEATURE = "evidenced_feature"
OBSERVED_AXIS_TEXT = "observed_axis_text"
PROPAGATED_CROSS_SHEET = "propagated_cross_sheet"
TCH_LABEL_MATCH_TOLERANCE_MM = 1.0

EVIDENCE_RANK = {
    EVIDENCED_DIRECT: 4,
    EVIDENCED_FEATURE: 3,
    OBSERVED_AXIS_TEXT: 2,
    PROPAGATED_CROSS_SHEET: 1,
}


class TchLabelCache:
    """Decode TCH payloads once per project run."""

    def __init__(self, raw_libredwg_path: str | Path | None) -> None:
        self.raw_libredwg_path = Path(raw_libredwg_path) if raw_libredwg_path else None
        self._sets: list[TchAxisLabelDecode] | None = None
        self._symbols: list[Any] | None = None

    @property
    def sets(self) -> list[TchAxisLabelDecode]:
        if self._sets is None:
            if self.raw_libredwg_path is None:
                self._sets = []
            else:
                self._sets = [
                    item
                    for item in decode_axis_label_sets(self.raw_libredwg_path)
                    if item.decoded
                ]
        return self._sets

    @property
    def symbols(self) -> list[Any]:
        if self._symbols is None:
            if self.raw_libredwg_path is None:
                self._symbols = []
            else:
                self._symbols = [
                    item
                    for item in decode_drawing_index_symbols(self.raw_libredwg_path)
                    if item.index_text
                    and item.anchor
                    and not item.target_text
                    and item.status in {"decoded", "layout_suspect"}
                ]
        return self._symbols


def empty_states(count: int) -> list[str | None]:
    return [None] * count


def stronger(new_state: str | None, old_state: str | None) -> bool:
    return EVIDENCE_RANK.get(new_state or "", 0) > EVIDENCE_RANK.get(old_state or "", 0)


def adopt_label(
    labels: list[str | None],
    states: list[str | None],
    index: int,
    value: str | None,
    state: str,
) -> bool:
    if not value or index < 0 or index >= len(labels):
        return False
    if labels[index] and not stronger(state, states[index] if index < len(states) else None):
        return False
    labels[index] = value
    while len(states) < len(labels):
        states.append(None)
    states[index] = state
    return True


def apply_label_map(
    lines: Sequence[Mapping[str, Any]],
    labels: list[str | None],
    states: list[str | None],
    mapping: Mapping[str, Any],
    state: str,
) -> None:
    for index, line in enumerate(lines):
        key = str(line["geometry_ref"]["occurrence_id"])
        payload = mapping.get(key)
        if payload is None:
            continue
        value = payload["value"] if isinstance(payload, Mapping) else payload
        adopt_label(labels, states, index, str(value) if value else None, state)


def recount_labels(detection: dict[str, Any]) -> None:
    numeric = detection.get("numeric_labels") or []
    letter = detection.get("letter_labels") or []
    detection["observed_label_count"] = sum(value is not None for value in (*numeric, *letter))
    if detection["observed_label_count"] and detection.get("status") in {
        "families_formed",
        "partial",
        "empty",
    }:
        detection["status"] = "labelled"


def merge_label_upgrades(
    primary: Mapping[str, dict[str, Any]],
    secondary: Mapping[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """AXIS_LABEL 优先；DRAWINGINDEX 作第二证据源，标签一致时合并证据。"""

    merged = {key: dict(value) for key, value in primary.items()}
    for family, upgrade in secondary.items():
        existing = merged.get(family)
        if existing is None:
            merged[family] = dict(upgrade)
            continue
        agrees = list(existing.get("labels") or []) == list(upgrade.get("labels") or [])
        evidence = list(
            dict.fromkeys(
                [
                    *(existing.get("evidence_refs") or []),
                    *(upgrade.get("evidence_refs") or []),
                ]
            )
        )
        basis = dict(existing.get("basis") or {})
        basis["corroborated_by"] = (upgrade.get("basis") or {}).get("method")
        basis["secondary_agrees"] = agrees
        existing["evidence_refs"] = evidence
        existing["basis"] = basis
        merged[family] = existing
    return merged


def spacings_match(decoded: Sequence[float], measured: Sequence[float]) -> bool:
    return len(decoded) == len(measured) and all(
        abs(decoded_value - measured_value) <= TCH_LABEL_MATCH_TOLERANCE_MM
        for decoded_value, measured_value in zip(decoded, measured)
    )


def anchor_orientation(
    anchor: Mapping[str, Any] | None,
    *,
    family: str,
    resolved_detections: Sequence[Mapping[str, Any]],
    count: int,
) -> str | None:
    if not anchor:
        return None
    start = anchor.get("start")
    end = anchor.get("end")
    if not (is_point(start) and is_point(end)):
        return None
    direction = unit((end[0] - start[0], end[1] - start[1]))
    if direction is None:
        return None
    normal = (-direction[1], direction[0])
    anchor_position = dot(
        ((start[0] + end[0]) / 2.0, (start[1] + end[1]) / 2.0),
        normal,
    )
    verdicts: set[str] = set()
    for detection in resolved_detections:
        axes = detection.get(f"{family}_axes") or []
        if len(axes) != count:
            continue
        axis_positions: list[float] | None = []
        for axis in axes:
            raw_start = axis.get("raw_start")
            raw_end = axis.get("raw_end")
            if not (is_point(raw_start) and is_point(raw_end)):
                axis_positions = None
                break
            axis_direction = unit(
                (raw_end[0] - raw_start[0], raw_end[1] - raw_start[1])
            )
            if axis_direction is None or abs(dot(axis_direction, normal)) > math.sin(
                ANGLE_TOLERANCE
            ):
                axis_positions = None
                break
            axis_positions.append(
                dot(
                    (
                        (raw_start[0] + raw_end[0]) / 2.0,
                        (raw_start[1] + raw_end[1]) / 2.0,
                    ),
                    normal,
                )
            )
        if not axis_positions:
            continue
        hits = [
            index
            for index, position in enumerate(axis_positions)
            if abs(position - anchor_position) <= TCH_LABEL_MATCH_TOLERANCE_MM
        ]
        if len(hits) != 1:
            continue
        if hits[0] == 0:
            verdicts.add("forward")
        elif hits[0] == count - 1:
            verdicts.add("reverse")
        else:
            verdicts.add("interior")
    if verdicts == {"forward"}:
        return "forward"
    if verdicts == {"reverse"}:
        return "reverse"
    return None


def verified_family_labels(
    decoded_sets: Sequence[TchAxisLabelDecode],
    *,
    family: str,
    positions: Sequence[float],
    resolved_detections: Sequence[Mapping[str, Any]],
    revision_key: str,
) -> dict[str, Any] | None:
    count = len(positions)
    if count < 2:
        return None
    measured = [
        positions[index + 1] - positions[index]
        for index in range(count - 1)
    ]
    verified: list[tuple[TchAxisLabelDecode, tuple[str, ...]]] = []
    orientation_ambiguous: list[TchAxisLabelDecode] = []
    for item in decoded_sets:
        if item.label_family != family:
            continue
        if len(item.labels) != count or len(item.spacings) != count - 1:
            continue
        forward = spacings_match(item.spacings, measured)
        reverse = spacings_match(tuple(reversed(item.spacings)), measured)
        if not forward and not reverse:
            continue
        if forward and reverse:
            orientation = anchor_orientation(
                item.anchor,
                family=family,
                resolved_detections=resolved_detections,
                count=count,
            )
            if orientation is None:
                orientation_ambiguous.append(item)
                continue
        else:
            orientation = "forward" if forward else "reverse"
        labels = (
            tuple(item.labels)
            if orientation == "forward"
            else tuple(reversed(item.labels))
        )
        verified.append((item, labels))
    if not verified:
        return None
    label_options = {labels for _, labels in verified}
    if len(label_options) != 1:
        return None
    labels = next(iter(label_options))
    if len(set(labels)) != len(labels):
        return None
    if any(
        tuple(sorted(item.labels)) != tuple(sorted(labels))
        for item in orientation_ambiguous
    ):
        return None
    handles = [item.handle for item, _ in verified]
    return {
        "labels": list(labels),
        "handles": handles,
        "evidence_refs": [
            source_record_id(revision_key, handle) for handle in handles
        ],
        "basis": {
            "method": "tch_axis_label_private_bitstream_decode",
            "evidence_state": EVIDENCED_DIRECT,
            "decoded_source_handles": handles,
            "cross_validation": (
                "decoded_label_count_equals_axis_count_and_decoded_spacings_"
                "match_measured_axis_spacing"
            ),
            "spacing_tolerance_mm": TCH_LABEL_MATCH_TOLERANCE_MM,
        },
    }


def tch_axis_label_upgrades(
    cache: TchLabelCache,
    *,
    revision_key: str,
    numeric_positions: Sequence[float],
    letter_positions: Sequence[float],
    resolved_detections: Sequence[Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    if not cache.sets:
        return {}
    upgrades: dict[str, dict[str, Any]] = {}
    for family, positions in (
        ("numeric", numeric_positions),
        ("letter", letter_positions),
    ):
        upgrade = verified_family_labels(
            cache.sets,
            family=family,
            positions=positions,
            resolved_detections=resolved_detections,
            revision_key=revision_key,
        )
        if upgrade is not None:
            upgrades[family] = upgrade
    return upgrades


def _collapse_axis_circle_hits(
    hits: Sequence[tuple[float, str, str]],
) -> list[tuple[float, str, list[str]]]:
    grouped: dict[str, list[tuple[float, str]]] = {}
    for projection, text, handle in hits:
        grouped.setdefault(text, []).append((projection, handle))
    collapsed: list[tuple[float, str, list[str]]] = []
    for text, rows in grouped.items():
        mid = median(row[0] for row in rows)
        collapsed.append((mid, text, [row[1] for row in rows]))
    collapsed.sort(key=lambda row: row[0])
    return collapsed


def verified_drawingindex_family(
    symbols: Sequence[Any],
    *,
    family: str,
    resolved_detections: Sequence[Mapping[str, Any]],
    revision_key: str,
) -> dict[str, Any] | None:
    pattern = NUMERIC_LABEL_RE if family == "numeric" else LETTER_LABEL_RE
    verified: list[tuple[tuple[str, ...], list[str]]] = []
    for detection in resolved_detections:
        basis = view_basis(detection)
        box = bbox(detection.get("view_bbox"))
        if basis is None or box is None:
            continue
        padded = pad_bbox(box, 0.12)
        axis_unit = basis["x_unit"] if family == "numeric" else basis["y_unit"]
        origin = basis["origin"]
        positions = (
            basis["x_positions"] if family == "numeric" else basis["y_positions"]
        )
        measured = [
            positions[index + 1] - positions[index]
            for index in range(len(positions) - 1)
        ]
        hits: list[tuple[float, str, str]] = []
        for item in symbols:
            text = str(item.index_text or "")
            classified = classify_axis_label(text)
            if classified is None or classified[1] != family:
                if not pattern.fullmatch(text):
                    continue
            point = (item.anchor or {}).get("position") or []
            if len(point) < 2:
                continue
            x, y = float(point[0]), float(point[1])
            if not point_in_bbox(x, y, padded):
                continue
            projection = dot((x - origin[0], y - origin[1]), axis_unit)
            hits.append(
                (projection, text.upper() if family == "letter" else text, item.handle)
            )
        collapsed = _collapse_axis_circle_hits(hits)
        if len(collapsed) != len(positions):
            continue
        spacings = [
            collapsed[index + 1][0] - collapsed[index][0]
            for index in range(len(collapsed) - 1)
        ]
        if not spacings_match(spacings, measured):
            continue
        labels = tuple(row[1] for row in collapsed)
        if len(set(labels)) != len(labels):
            continue
        verified.append((labels, [handle for row in collapsed for handle in row[2]]))
    if not verified:
        return None
    label_options = {labels for labels, _ in verified}
    if len(label_options) != 1:
        return None
    labels = next(iter(label_options))
    handles = list(dict.fromkeys(handle for _, group in verified for handle in group))
    return {
        "labels": list(labels),
        "handles": handles,
        "evidence_refs": [source_record_id(revision_key, handle) for handle in handles],
        "basis": {
            "method": "tch_drawingindex_axis_circle_bitstream_decode",
            "evidence_state": EVIDENCED_DIRECT,
            "decoded_source_handles": handles,
            "cross_validation": (
                "axis_circle_count_equals_axis_count_and_anchor_spacings_"
                "match_measured_axis_spacing"
            ),
            "spacing_tolerance_mm": TCH_LABEL_MATCH_TOLERANCE_MM,
            "corroborating_view_count": len(verified),
        },
    }


def tch_drawingindex_label_upgrades(
    cache: TchLabelCache,
    *,
    revision_key: str,
    resolved_detections: Sequence[Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    if not cache.symbols or not resolved_detections:
        return {}
    upgrades: dict[str, dict[str, Any]] = {}
    for family in ("numeric", "letter"):
        upgrade = verified_drawingindex_family(
            cache.symbols,
            family=family,
            resolved_detections=resolved_detections,
            revision_key=revision_key,
        )
        if upgrade is not None:
            upgrades[family] = upgrade
    return upgrades


def apply_tch_upgrades(
    detection: dict[str, Any],
    *,
    cache: TchLabelCache | None,
    revision_key: str,
) -> dict[str, Any]:
    if cache is None:
        return detection
    basis = view_basis(detection)
    if basis is None:
        return detection
    upgrades = merge_label_upgrades(
        tch_axis_label_upgrades(
            cache,
            revision_key=revision_key,
            numeric_positions=basis["x_positions"],
            letter_positions=basis["y_positions"],
            resolved_detections=[detection],
        ),
        tch_drawingindex_label_upgrades(
            cache,
            revision_key=revision_key,
            resolved_detections=[detection],
        ),
    )
    if not upgrades:
        return detection
    numeric_labels = list(detection.get("numeric_labels") or [])
    letter_labels = list(detection.get("letter_labels") or [])
    numeric_states = list(detection.get("numeric_label_states") or empty_states(len(numeric_labels)))
    letter_states = list(detection.get("letter_label_states") or empty_states(len(letter_labels)))
    evidence = list(detection.get("evidence_refs") or [])
    for family, labels, states in (
        ("numeric", numeric_labels, numeric_states),
        ("letter", letter_labels, letter_states),
    ):
        upgrade = upgrades.get(family)
        if upgrade is None:
            continue
        for index, value in enumerate(upgrade.get("labels") or []):
            adopt_label(labels, states, index, str(value), EVIDENCED_DIRECT)
        evidence.extend(upgrade.get("evidence_refs") or [])
    detection["numeric_labels"] = numeric_labels
    detection["letter_labels"] = letter_labels
    detection["numeric_label_states"] = numeric_states
    detection["letter_label_states"] = letter_states
    detection["evidence_refs"] = list(dict.fromkeys(evidence))
    basis_note = dict(detection.get("recognition_basis") or {})
    basis_note["tch_label_upgrade"] = {
        family: upgrade.get("basis") for family, upgrade in upgrades.items()
    }
    detection["recognition_basis"] = basis_note
    recount_labels(detection)
    return detection


def collect_slot_labels(
    detections: Sequence[Mapping[str, Any]],
    *,
    numeric_slots: int,
    letter_slots: int,
) -> dict[str, Any]:
    """按共享轴网格子汇总各页已读轴号，缺轴的页不会把后面的号挤到前面。"""

    donor = {
        "numeric_labels": [None] * numeric_slots,
        "letter_labels": [None] * letter_slots,
        "numeric_label_states": empty_states(numeric_slots),
        "letter_label_states": empty_states(letter_slots),
    }
    for detection in detections:
        alignment = detection.get("alignment") or {}
        for family, slot_count in (("numeric", numeric_slots), ("letter", letter_slots)):
            labels = list(detection.get(f"{family}_labels") or [])
            states = list(detection.get(f"{family}_label_states") or empty_states(len(labels)))
            mapping = alignment.get(f"{family}_ref_indices")
            if mapping is None:
                mapping = list(range(len(labels)))
            for local, slot in enumerate(mapping):
                if slot is None or slot >= slot_count or local >= len(labels):
                    continue
                state = states[local] if local < len(states) else None
                adopt_label(
                    donor[f"{family}_labels"],
                    donor[f"{family}_label_states"],
                    int(slot),
                    labels[local],
                    state or OBSERVED_AXIS_TEXT,
                )
    recount_labels(donor)
    return donor


def propagate_cross_sheet_labels(
    reference: Mapping[str, Any],
    aligned: dict[str, Any],
) -> dict[str, Any]:
    """按共享格子把参考轴号抄到本页空位。本页已有直读/泡/TCH 的格子不覆盖。"""

    alignment = aligned.get("alignment") or {}
    for family in ("numeric", "letter"):
        ref_labels = list(reference.get(f"{family}_labels") or [])
        labels = list(aligned.get(f"{family}_labels") or [])
        states = list(aligned.get(f"{family}_label_states") or empty_states(len(labels)))
        mapping = alignment.get(f"{family}_ref_indices")
        if mapping is None:
            pairs = [
                (index, index)
                for index in range(min(len(ref_labels), len(labels)))
            ]
        else:
            pairs = [
                (local, slot)
                for local, slot in enumerate(mapping)
                if slot is not None
            ]
        for local, slot in pairs:
            if slot >= len(ref_labels) or local >= len(labels):
                continue
            value = ref_labels[slot]
            if not value or labels[local]:
                continue
            adopt_label(labels, states, local, str(value), PROPAGATED_CROSS_SHEET)
        aligned[f"{family}_labels"] = labels
        aligned[f"{family}_label_states"] = states
    recount_labels(aligned)
    basis = dict(aligned.get("recognition_basis") or {})
    basis["label_propagation"] = "propagated_cross_sheet"
    aligned["recognition_basis"] = basis
    return aligned


def write_back_aligned_labels(
    original: dict[str, Any],
    aligned: Mapping[str, Any],
) -> None:
    alignment = aligned.get("alignment") or {}
    wrote = False
    for family, obs_key, legacy_key in (
        ("numeric", "numeric_obs_indices", "numeric_indices"),
        ("letter", "letter_obs_indices", "letter_indices"),
    ):
        indices = alignment.get(obs_key)
        if indices is None and alignment.get("kind") == "subset":
            indices = alignment.get(legacy_key)
        if indices is None:
            continue
        wrote = True
        src_labels = list(aligned.get(f"{family}_labels") or [])
        src_states = list(aligned.get(f"{family}_label_states") or [])
        dst_labels = list(original.get(f"{family}_labels") or [])
        dst_states = list(
            original.get(f"{family}_label_states") or empty_states(len(dst_labels))
        )
        for local, obs_index in enumerate(indices):
            if local >= len(src_labels) or obs_index >= len(dst_labels):
                continue
            value = src_labels[local]
            state = src_states[local] if local < len(src_states) else None
            if value and (
                not dst_labels[obs_index]
                or stronger(state, dst_states[obs_index] if obs_index < len(dst_states) else None)
            ):
                dst_labels[obs_index] = value
                while len(dst_states) <= obs_index:
                    dst_states.append(None)
                dst_states[obs_index] = state
        original[f"{family}_labels"] = dst_labels
        original[f"{family}_label_states"] = dst_states
    if not wrote:
        original["numeric_labels"] = list(aligned.get("numeric_labels") or [])
        original["letter_labels"] = list(aligned.get("letter_labels") or [])
        original["numeric_label_states"] = list(aligned.get("numeric_label_states") or [])
        original["letter_label_states"] = list(aligned.get("letter_label_states") or [])
    recount_labels(original)
