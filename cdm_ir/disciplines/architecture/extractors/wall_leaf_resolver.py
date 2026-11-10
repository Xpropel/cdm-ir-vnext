"""页/视图内的墙厚共识与墙带候选消歧。

本模块只消费 :class:`wall_leaf.WallLeaf`，不改变双线墙候选的生成契约。
一次调用必须只传入同一页或同一视图的候选，
以免不同图页的标称墙厚互相污染。

解析分四步：

1. 合并几何上近重复的候选；
2. 将共享主墙面或墙带高度重叠的候选组成局部冲突组；
3. 按独立冲突组投票，在页/视图内得到多峰标称墙厚辅助证据；
4. 建立与墙厚投票无关的非共线墙带网络证据；
5. 局部冲突先用同作用域具名轴线消歧；
6. 无唯一轴线结论时，才用已解决的门径向线/窗扇线居中关系作旁证。

标称墙厚从候选测量值计算，不包含墙厚数值或图层名白名单。
墙厚共识只能收敛 nominal thickness，不能单独完成墙身身份。
"""

from __future__ import annotations

import hashlib
import json
import math
import statistics
from dataclasses import dataclass, replace
from typing import Any, Callable, Mapping, Sequence

from cdm_ir.source.units import (
    millimeters_to_native,
    native_to_millimeters,
    resolved_unit_scale,
)

from cdm_ir.disciplines.architecture.extractors.wall_leaf import (
    MIN_LENGTH,
    PARALLEL_COSINE,
    WallLeaf,
    wall_bands_join,
    wall_face_physical_key,
)
from cdm_ir.disciplines.architecture.rules.wall_site import drafting_exclusion_reason
from cdm_ir.primitives.line_kind import KIND_DASHED, line_kind

SELECTED = "selected"
REJECTED = "rejected"
AMBIGUOUS = "ambiguous"


@dataclass(frozen=True)
class WallResolverConfig:
    """几何与共识门槛。

    所有距离与 ``WallLeaf`` 使用同一坐标单位。默认值只是测量容差，
    不代表任何预设墙厚。
    """

    angle_tolerance_degrees: float = 5.0
    absolute_distance_tolerance: float = 5.0
    relative_distance_tolerance: float = 0.02
    duplicate_overlap_ratio: float = 0.98
    conflict_longitudinal_overlap_ratio: float = 0.60
    conflict_band_overlap_ratio: float = 0.80
    absolute_thickness_tolerance: float = 5.0
    relative_thickness_tolerance: float = 0.02
    minimum_independent_mode_support: int = 2
    axis_center_tolerance_ratio: float = 0.10
    axis_min_overlap_ratio: float = 0.60
    opening_center_tolerance_ratio: float = 0.25
    opening_min_overlap_ratio: float = 0.50
    opening_score_tie_tolerance: float = 0.02


@dataclass(frozen=True)
class NominalThicknessMode:
    """页/视图内一个由独立空间位点支持的墙厚峰。"""

    nominal_thickness: float
    measured_min: float
    measured_max: float
    candidate_indexes: tuple[int, ...]
    candidate_keys: tuple[str, ...]
    independent_support: int
    support_length: float
    supported: bool
    basis: str = "independent_site_weighted_median"

    def as_record(self) -> dict[str, Any]:
        return {
            "nominal": self.nominal_thickness,
            "measured_range": [self.measured_min, self.measured_max],
            "candidate_indexes": list(self.candidate_indexes),
            "candidate_keys": list(self.candidate_keys),
            "independent_support": self.independent_support,
            "support_length": self.support_length,
            "supported": self.supported,
            "basis": self.basis,
        }


@dataclass(frozen=True)
class WallLeafDecision:
    """一个原始墙带候选的可审计决策。"""

    candidate_index: int
    wall: WallLeaf
    status: str
    measured_thickness: float
    nominal_thickness: float | None
    basis: str
    scope_id: str
    conflict_indexes: tuple[int, ...] = ()
    duplicate_of: int | None = None
    candidate_key: str = ""
    conflict_keys: tuple[str, ...] = ()
    duplicate_of_key: str | None = None
    axis_alignment: Mapping[str, Any] | None = None
    opening_alignment: Mapping[str, Any] | None = None
    identity_support: Mapping[str, Any] | None = None
    alternatives: tuple[Mapping[str, Any], ...] = ()
    rejection_reason: str | None = None

    def resolution_record(self) -> dict[str, Any]:
        units = self.wall.unit_context()
        measured_mm = self.wall.thickness_mm
        if measured_mm is None:
            measured_mm = native_to_millimeters(self.measured_thickness, units)
        nominal_mm = (
            native_to_millimeters(self.nominal_thickness, units)
            if self.nominal_thickness is not None
            else None
        )
        return {
            "status": self.status,
            "measured": round(measured_mm, 3) if measured_mm is not None else None,
            "nominal": round(nominal_mm, 3) if nominal_mm is not None else None,
            "measured_mm": round(measured_mm, 3) if measured_mm is not None else None,
            "nominal_mm": round(nominal_mm, 3) if nominal_mm is not None else None,
            "measured_native": self.measured_thickness,
            "nominal_native": self.nominal_thickness,
            "length_unit": units.get("name"),
            "coordinate_unit_status": units.get("status"),
            "unit_scale_to_meters": units.get("scale_to_meters"),
            "unit_conversion_basis": units.get("basis"),
            "basis": self.basis,
            "scope_id": self.scope_id,
            "candidate_key": self.candidate_key,
            "conflict_indexes": list(self.conflict_indexes),
            "conflict_keys": list(self.conflict_keys),
            "duplicate_of": self.duplicate_of,
            "duplicate_of_key": self.duplicate_of_key,
            "axis_alignment": dict(self.axis_alignment or {}),
            "opening_alignment": dict(self.opening_alignment or {}),
            "identity_support": dict(self.identity_support or {}),
            "alternatives": [dict(item) for item in self.alternatives],
            "rejection_reason": self.rejection_reason,
        }

    def as_record(self) -> dict[str, Any]:
        """保留旧 ``WallLeaf.as_record`` 字段，只追加独立解析块。"""

        record = self.wall.as_record()
        refs = list(record.get("evidence_refs") or ())
        for match in (self.axis_alignment or {}).get("matches") or ():
            for ref in match.get("source_entity_refs") or ():
                text = str(ref or "").strip()
                if text and text not in refs:
                    refs.append(text)
        for match in (self.opening_alignment or {}).get("matches") or ():
            for ref in match.get("source_entity_refs") or ():
                text = str(ref or "").strip()
                if text and text not in refs:
                    refs.append(text)
        record["evidence_refs"] = refs
        record["wall_resolution"] = self.resolution_record()
        return record


@dataclass(frozen=True)
class WallResolution:
    """一页/视图的墙带解析结果。"""

    scope_id: str
    decisions: tuple[WallLeafDecision, ...]
    thickness_modes: tuple[NominalThicknessMode, ...]

    @property
    def selected(self) -> tuple[WallLeafDecision, ...]:
        return tuple(item for item in self.decisions if item.status == SELECTED)

    @property
    def rejected(self) -> tuple[WallLeafDecision, ...]:
        return tuple(item for item in self.decisions if item.status == REJECTED)

    @property
    def ambiguous(self) -> tuple[WallLeafDecision, ...]:
        return tuple(item for item in self.decisions if item.status == AMBIGUOUS)


@dataclass(frozen=True)
class _WallGeometry:
    start: tuple[float, float]
    end: tuple[float, float]
    midpoint: tuple[float, float]
    axis: tuple[float, float]
    normal: tuple[float, float]
    length: float
    thickness: float
    primary_face_refs: frozenset[str]
    primary_face_keys: frozenset[str]


@dataclass(frozen=True)
class _OpeningCutSegment:
    """不带编号语义的物理洞口切线。

    ``door_radial`` 的两根径向线同权；后续只会用与墙轴平行的
    那一根。这里不保存 mark 或文字中心，避免宿主消歧被注写座位污染。
    """

    segment_key: str
    role: str
    start: tuple[float, float]
    end: tuple[float, float]
    axis: tuple[float, float]
    length: float
    view_ref: str | None
    coordinate_frame_ref: str | None
    source_entity_refs: tuple[str, ...]
    primary_face_keys: tuple[str, ...]


def resolve_wall_leaves(
    walls: Sequence[WallLeaf],
    *,
    scope_id: str = "local",
    config: WallResolverConfig | None = None,
    named_axes: Sequence[Mapping[str, Any]] = (),
    table_lattices: Sequence[Mapping[str, Any]] = (),
    opening_geometries: Sequence[Mapping[str, Any]] = (),
    seated_door_geometries: Sequence[Mapping[str, Any]] = (),
    view_ref: str | None = None,
    coordinate_frame_ref: str | None = None,
) -> WallResolution:
    """去重、识别局部冲突，并推导页/视图内多峰标称墙厚。

    返回顺序与输入顺序一致。消歧采取保守策略：厚度共识只给标称值，
    不单独完成无冲突候选的墙身身份，也不裁决互相冲突的墙带。
    候选还须有非共线墙网、唯一具名轴或唯一洞口切线旁证。具名轴线的
    唯一结论优先；只有当局部冲突未被轴线解决时，才允许同
    view/frame 内的门径向线或窗扇线给
    唯一最居中候选作旁证。等价匹配、相互冲突的多个切线或作用域不明
    时仍保留 ``ambiguous``；不用输入顺序、图层名或编号文字强行选一。

    窗扇/门径向与墙面共实例是循环证据：不得当洞口切线旁证，也不得
    给假厚投票。它不能一票否决已是双线、页内共识厚、唯一具名轴居中、
    且已入座门铰落在该厚带内的墙叶（门联窗把扇线画在墙面上）。
    """

    scope = str(scope_id or "local")
    if not walls:
        return WallResolution(scope_id=scope, decisions=(), thickness_modes=())
    if not _walls_have_one_resolved_unit(walls):
        return WallResolution(
            scope_id=scope,
            decisions=tuple(
                _decision(
                    index,
                    walls,
                    status=AMBIGUOUS,
                    nominal=None,
                    basis="ambiguous:coordinate_unit_unresolved_or_conflicting",
                    scope_id=scope,
                    identity_support={
                        "status": "unresolved_coordinate_unit",
                        "basis": "coordinate_unit_must_resolve_before_wall_identity",
                    },
                )
                for index in range(len(walls))
            ),
            thickness_modes=(),
        )
    settings = config or _default_config_for_walls(walls)
    scoped_axes = _normalise_named_axes(named_axes)

    geometries = tuple(_wall_geometry(item) for item in walls)
    site_rejections = {
        index: reason
        for index, wall in enumerate(walls)
        if (
            reason := drafting_exclusion_reason(
                wall,
                named_axes=named_axes,
                table_lattices=table_lattices,
            )
        )
    }
    duplicate_components, nontransitive_duplicate_chains = _duplicate_components(
        tuple(range(len(walls))),
        lambda left, right: _are_near_duplicates(
            geometries[left], geometries[right], settings
        ),
    )
    representative_of: dict[int, int] = {}
    representative_thickness: dict[int, float] = {}
    representatives: list[int] = []
    for component in (*duplicate_components, *nontransitive_duplicate_chains):
        representative = max(
            component,
            key=lambda index: _candidate_quality(
                index, walls, geometries, scoped_axes, settings
            ),
        )
        representatives.append(representative)
        representative_thickness[representative] = float(
            statistics.median(walls[index].thickness for index in component)
        )
        for index in component:
            representative_of[index] = representative
    representatives.sort()
    candidate_keys = {
        index: _stable_wall_key(walls[index]) for index in range(len(walls))
    }

    conflict_neighbors: dict[int, set[int]] = {
        index: set() for index in representatives
    }
    for position, left in enumerate(representatives):
        for right in representatives[position + 1 :]:
            if not _are_conflicting_bands(
                geometries[left], geometries[right], settings
            ):
                continue
            conflict_neighbors[left].add(right)
            conflict_neighbors[right].add(left)
    scoped_openings = _normalise_opening_cut_segments(
        opening_geometries,
        expected_view_ref=_clean_ref(view_ref),
        expected_frame_ref=_clean_ref(coordinate_frame_ref),
    )
    opening_alignment = {
        index: _opening_alignment(geometries[index], scoped_openings, settings)
        for index in representatives
    }
    circular_face_indexes = {
        index
        for index in representatives
        if opening_alignment[index].get("excluded_circular_segments")
    }
    axis_face_rejections = {
        index
        for index in representatives
        if _axis_used_as_primary_face(geometries[index], scoped_axes, settings)
    }
    dashed_face_rejections = {
        index
        for index in representatives
        if _dashed_primary_face(walls[index])
    }
    opening_remnant_rejections = {
        index
        for index in representatives
        if _opening_cut_remnant(
            geometries[index], opening_alignment[index], settings
        )
    }
    axis_alignment = {
        index: _axis_alignment(geometries[index], scoped_axes, settings)
        for index in representatives
    }
    # 扇线当墙面的候选不得给假厚投票（140mm 门块），即使后面被豁免。
    mode_exclusions = circular_face_indexes.union(
        index for index in representatives if index in site_rejections
    ).union(
        axis_face_rejections, dashed_face_rejections, opening_remnant_rejections
    )
    modes, mode_of = _build_thickness_modes(
        representatives,
        geometries,
        representative_thickness,
        candidate_keys,
        conflict_neighbors,
        settings,
        excluded_support_indexes=mode_exclusions,
    )
    seated_hinges = _seated_door_hinges(
        seated_door_geometries,
        expected_view_ref=_clean_ref(view_ref),
        expected_frame_ref=_clean_ref(coordinate_frame_ref),
    )
    opening_primary_face_rejections = {
        index
        for index in circular_face_indexes
        if not _sash_on_consensus_axis_band(
            geometries[index],
            mode_of[index],
            axis_alignment[index],
            seated_hinges,
            settings,
        )
    }
    support_exclusions = opening_primary_face_rejections.union(
        index for index in representatives if index in site_rejections
    ).union(
        axis_face_rejections, dashed_face_rejections, opening_remnant_rejections
    )
    # 豁免只撤一票否决，仍不得当墙网节点，避免把邻接假厚短段带进 selected。
    network_exclusions = support_exclusions.union(circular_face_indexes)
    wall_network_support = _wall_network_support(
        representatives,
        walls,
        geometries,
        candidate_keys,
        excluded_indexes=network_exclusions,
    )
    unique_opening_identity_segments = _unique_opening_identity_segments(
        representatives,
        opening_alignment,
        excluded_indexes=support_exclusions,
        tie_tolerance=settings.opening_score_tie_tolerance,
    )

    decisions: dict[int, WallLeafDecision] = {}
    supported_indexes = {
        index
        for index in representatives
        if mode_of[index].supported
        and index not in support_exclusions
    }
    uniquely_axis_centered = {
        index
        for index in representatives
        if axis_alignment[index]["status"] == "resolved_unique_named_axis"
        and index not in support_exclusions
    }
    independently_supported = {
        index
        for index in representatives
        if (
            wall_network_support[index]["status"]
            == "resolved_non_collinear_wall_network_component"
            or index in uniquely_axis_centered
            or unique_opening_identity_segments.get(index)
        )
        and index not in support_exclusions
    }
    conflict_free_selected = {
        index
        for index in supported_indexes.intersection(independently_supported)
        if not conflict_neighbors[index]
    }
    axis_selected: set[int] = set()
    for index in representatives:
        if not conflict_neighbors[index]:
            continue
        local = {index, *conflict_neighbors[index]}.difference(support_exclusions)
        centered = local.intersection(uniquely_axis_centered)
        if len(centered) == 1:
            axis_selected.update(centered)

    thickness_selected = _unique_supported_thickness_indexes(
        representatives,
        walls,
        geometries,
        conflict_neighbors,
        mode_of,
        wall_network_support,
        axis_selected=axis_selected,
        support_exclusions=support_exclusions,
        axes=scoped_axes,
        config=settings,
    )

    opening_selected, opening_local_status = _opening_selected_indexes(
        representatives,
        conflict_neighbors,
        opening_alignment,
        axis_selected=axis_selected,
        tie_tolerance=settings.opening_score_tie_tolerance,
    )
    opening_selected.difference_update(support_exclusions)

    for index in representatives:
        mode = mode_of[index]
        conflicts = tuple(sorted(conflict_neighbors[index]))
        identity_support = _identity_support_record(
            index,
            wall_network_support,
            axis_alignment,
            unique_opening_identity_segments,
        )
        alternatives = _alternative_records(
            index,
            conflicts,
            walls,
            mode_of,
            candidate_keys,
            axis_alignment,
            opening_alignment,
        )
        if index in site_rejections:
            decisions[index] = _decision(
                index,
                walls,
                status=REJECTED,
                nominal=None,
                basis="rejected:" + site_rejections[index],
                scope_id=scope,
                conflicts=conflicts,
                axis_alignment=axis_alignment[index],
                opening_alignment=opening_alignment[index],
                identity_support=identity_support,
                alternatives=alternatives,
                rejection_reason=site_rejections[index],
            )
        elif index in opening_primary_face_rejections:
            decisions[index] = _decision(
                index,
                walls,
                status=REJECTED,
                nominal=None,
                basis="rejected:opening_cut_used_as_primary_face",
                scope_id=scope,
                conflicts=conflicts,
                axis_alignment=axis_alignment[index],
                opening_alignment=opening_alignment[index],
                identity_support=identity_support,
                alternatives=alternatives,
            )
        elif index in axis_face_rejections:
            decisions[index] = _decision(
                index,
                walls,
                status=REJECTED,
                nominal=None,
                basis="rejected:axis_used_as_primary_face",
                scope_id=scope,
                conflicts=conflicts,
                axis_alignment=axis_alignment[index],
                opening_alignment=opening_alignment[index],
                identity_support=identity_support,
                alternatives=alternatives,
            )
        elif index in dashed_face_rejections:
            decisions[index] = _decision(
                index,
                walls,
                status=REJECTED,
                nominal=None,
                basis="rejected:dashed_primary_face",
                scope_id=scope,
                conflicts=conflicts,
                axis_alignment=axis_alignment[index],
                opening_alignment=opening_alignment[index],
                identity_support=identity_support,
                alternatives=alternatives,
            )
        elif index in opening_remnant_rejections:
            decisions[index] = _decision(
                index,
                walls,
                status=REJECTED,
                nominal=None,
                basis="rejected:opening_cut_remnant_segment",
                scope_id=scope,
                conflicts=conflicts,
                axis_alignment=axis_alignment[index],
                opening_alignment=opening_alignment[index],
                identity_support=identity_support,
                alternatives=alternatives,
            )
        elif index in axis_selected:
            decisions[index] = _decision(
                index,
                walls,
                status=SELECTED,
                nominal=mode.nominal_thickness,
                basis="selected:unique_named_axis_centerline_in_local_conflict",
                scope_id=scope,
                conflicts=conflicts,
                axis_alignment=axis_alignment[index],
                opening_alignment=opening_alignment[index],
                identity_support=identity_support,
                alternatives=alternatives,
            )
        elif conflicts and conflict_neighbors[index].intersection(axis_selected):
            decisions[index] = _decision(
                index,
                walls,
                status=REJECTED,
                nominal=mode.nominal_thickness if mode.supported else None,
                basis="rejected:off_axis_local_conflict_alternative",
                scope_id=scope,
                conflicts=conflicts,
                axis_alignment=axis_alignment[index],
                opening_alignment=opening_alignment[index],
                identity_support=identity_support,
                alternatives=alternatives,
            )
        elif index in thickness_selected:
            decisions[index] = _decision(
                index,
                walls,
                status=SELECTED,
                nominal=mode.nominal_thickness,
                basis=(
                    "selected:unique_page_supported_thickness_in_local_conflict"
                ),
                scope_id=scope,
                conflicts=conflicts,
                axis_alignment=axis_alignment[index],
                opening_alignment=opening_alignment[index],
                identity_support=identity_support,
                alternatives=alternatives,
            )
        elif conflicts and conflict_neighbors[index].intersection(thickness_selected):
            decisions[index] = _decision(
                index,
                walls,
                status=REJECTED,
                nominal=mode.nominal_thickness if mode.supported else None,
                basis="rejected:off_supported_thickness_local_alternative",
                scope_id=scope,
                conflicts=conflicts,
                axis_alignment=axis_alignment[index],
                opening_alignment=opening_alignment[index],
                identity_support=identity_support,
                alternatives=alternatives,
            )
        elif index in opening_selected:
            decisions[index] = _decision(
                index,
                walls,
                status=SELECTED,
                nominal=mode.nominal_thickness if mode.supported else None,
                basis="selected:unique_opening_cut_centerline_in_local_conflict",
                scope_id=scope,
                conflicts=conflicts,
                axis_alignment=axis_alignment[index],
                opening_alignment=opening_alignment[index],
                identity_support=identity_support,
                alternatives=alternatives,
            )
        elif conflicts and conflict_neighbors[index].intersection(opening_selected):
            decisions[index] = _decision(
                index,
                walls,
                status=REJECTED,
                nominal=mode.nominal_thickness if mode.supported else None,
                basis="rejected:off_opening_cut_local_conflict_alternative",
                scope_id=scope,
                conflicts=conflicts,
                axis_alignment=axis_alignment[index],
                opening_alignment=opening_alignment[index],
                identity_support=identity_support,
                alternatives=alternatives,
            )
        elif conflicts:
            centered = {index, *conflicts}.difference(
                support_exclusions
            ).intersection(uniquely_axis_centered)
            local_status = opening_local_status.get(index)
            if local_status in {"equivalent_best", "conflicting_winners"} and (
                _short_opening_conflict_remnant(geometries[index], walls[index])
            ):
                decisions[index] = _decision(
                    index,
                    walls,
                    status=REJECTED,
                    nominal=None,
                    basis="rejected:opening_cut_remnant_segment",
                    scope_id=scope,
                    conflicts=conflicts,
                    axis_alignment=axis_alignment[index],
                    opening_alignment=opening_alignment[index],
                    identity_support=identity_support,
                    alternatives=alternatives,
                )
                continue
            if local_status == "equivalent_best":
                basis = "ambiguous:equivalent_opening_cut_local_alternatives"
            elif local_status == "conflicting_winners":
                basis = "ambiguous:conflicting_opening_cut_local_alternatives"
            else:
                basis = (
                    "ambiguous:multiple_named_axis_centered_local_alternatives"
                    if len(centered) > 1
                    else "ambiguous:no_unique_named_axis_centered_local_alternative"
                )
            decisions[index] = _decision(
                index,
                walls,
                status=AMBIGUOUS,
                nominal=mode.nominal_thickness if mode.supported else None,
                basis=basis,
                scope_id=scope,
                conflicts=conflicts,
                axis_alignment=axis_alignment[index],
                opening_alignment=opening_alignment[index],
                identity_support=identity_support,
                alternatives=alternatives,
            )
        elif index in conflict_free_selected:
            if index in uniquely_axis_centered:
                basis = "selected:unique_named_axis_with_page_view_thickness_consensus"
            elif unique_opening_identity_segments.get(index):
                basis = "selected:unique_opening_cut_with_page_view_thickness_consensus"
            else:
                basis = (
                    "selected:non_collinear_wall_network_with_"
                    "page_view_thickness_consensus"
                )
            decisions[index] = _decision(
                index,
                walls,
                status=SELECTED,
                nominal=mode.nominal_thickness,
                basis=basis,
                scope_id=scope,
                axis_alignment=axis_alignment[index],
                opening_alignment=opening_alignment[index],
                identity_support=identity_support,
            )
        elif not conflicts and mode.supported:
            decisions[index] = _decision(
                index,
                walls,
                status=AMBIGUOUS,
                nominal=mode.nominal_thickness,
                basis=(
                    "ambiguous:page_view_thickness_consensus_without_"
                    "independent_wall_identity_evidence"
                ),
                scope_id=scope,
                axis_alignment=axis_alignment[index],
                opening_alignment=opening_alignment[index],
                identity_support=identity_support,
            )
        else:
            decisions[index] = _decision(
                index,
                walls,
                status=AMBIGUOUS,
                nominal=None,
                basis="ambiguous:insufficient_independent_thickness_support",
                scope_id=scope,
                axis_alignment=axis_alignment[index],
                opening_alignment=opening_alignment[index],
                identity_support=identity_support,
            )

    _reject_finish_or_offset_faces(
        decisions,
        walls,
        geometries,
        representatives,
        candidate_keys,
        settings,
        scope,
        scoped_axes,
        scoped_openings,
    )

    for index, representative in representative_of.items():
        if index == representative:
            continue
        if index in site_rejections:
            decisions[index] = _decision(
                index,
                walls,
                status=REJECTED,
                nominal=None,
                basis="rejected:" + site_rejections[index],
                scope_id=scope,
                conflicts=(representative,),
                duplicate_of=representative,
                axis_alignment=_axis_alignment(geometries[index], scoped_axes, settings),
                opening_alignment=_opening_alignment(
                    geometries[index], scoped_openings, settings
                ),
                rejection_reason=site_rejections[index],
            )
            continue
        representative_decision = decisions[representative]
        decisions[index] = _decision(
            index,
            walls,
            status=REJECTED,
            nominal=representative_decision.nominal_thickness,
            basis="rejected:near_duplicate",
            scope_id=scope,
            conflicts=(representative,),
            duplicate_of=representative,
            axis_alignment=_axis_alignment(geometries[index], scoped_axes, settings),
            opening_alignment=_opening_alignment(
                geometries[index], scoped_openings, settings
            ),
            alternatives=(
                {
                    "candidate_key": candidate_keys[representative],
                    "relation": "near_duplicate_of",
                    "status": representative_decision.status,
                },
            ),
        )

    for index, reason in site_rejections.items():
        if decisions.get(index) is not None and decisions[index].rejection_reason == reason:
            continue
        decisions[index] = _decision(
            index,
            walls,
            status=REJECTED,
            nominal=None,
            basis="rejected:" + reason,
            scope_id=scope,
            axis_alignment=_axis_alignment(geometries[index], scoped_axes, settings)
            if index < len(geometries)
            else None,
            opening_alignment=_opening_alignment(
                geometries[index], scoped_openings, settings
            )
            if index < len(geometries)
            else None,
            rejection_reason=reason,
        )

    return WallResolution(
        scope_id=scope,
        decisions=tuple(decisions[index] for index in range(len(walls))),
        thickness_modes=tuple(modes),
    )


def _decision(
    index: int,
    walls: Sequence[WallLeaf],
    *,
    status: str,
    nominal: float | None,
    basis: str,
    scope_id: str,
    conflicts: Sequence[int] = (),
    duplicate_of: int | None = None,
    axis_alignment: Mapping[str, Any] | None = None,
    opening_alignment: Mapping[str, Any] | None = None,
    identity_support: Mapping[str, Any] | None = None,
    alternatives: Sequence[Mapping[str, Any]] = (),
    rejection_reason: str | None = None,
) -> WallLeafDecision:
    return WallLeafDecision(
        candidate_index=index,
        wall=walls[index],
        status=status,
        measured_thickness=float(walls[index].thickness),
        nominal_thickness=nominal,
        basis=basis,
        scope_id=scope_id,
        conflict_indexes=tuple(item for item in conflicts if item != index),
        duplicate_of=duplicate_of,
        candidate_key=_stable_wall_key(walls[index]),
        conflict_keys=tuple(
            sorted(
                _stable_wall_key(walls[item])
                for item in conflicts
                if item != index
            )
        ),
        duplicate_of_key=(
            _stable_wall_key(walls[duplicate_of]) if duplicate_of is not None else None
        ),
        axis_alignment=dict(axis_alignment or {}),
        opening_alignment=dict(opening_alignment or {}),
        identity_support=dict(identity_support or {}),
        alternatives=tuple(dict(item) for item in alternatives),
        rejection_reason=rejection_reason,
    )


def _walls_have_one_resolved_unit(walls: Sequence[WallLeaf]) -> bool:
    scales = [resolved_unit_scale(wall.unit_context()) for wall in walls]
    if any(scale is None for scale in scales):
        return False
    resolved = [float(scale) for scale in scales if scale is not None]
    return bool(resolved) and all(
        math.isclose(resolved[0], scale, rel_tol=0.0, abs_tol=1e-15)
        for scale in resolved[1:]
    )


def _default_config_for_walls(walls: Sequence[WallLeaf]) -> WallResolverConfig:
    default = WallResolverConfig()
    absolute_distance = millimeters_to_native(5.0, walls[0].unit_context())
    if absolute_distance is None:
        return default
    return replace(
        default,
        absolute_distance_tolerance=absolute_distance,
        absolute_thickness_tolerance=absolute_distance,
    )


def _alternative_records(
    index: int,
    conflicts: Sequence[int],
    walls: Sequence[WallLeaf],
    mode_of: Mapping[int, NominalThicknessMode],
    candidate_keys: Mapping[int, str],
    axis_alignment: Mapping[int, Mapping[str, Any]],
    opening_alignment: Mapping[int, Mapping[str, Any]],
) -> tuple[Mapping[str, Any], ...]:
    records: list[Mapping[str, Any]] = []
    for other in conflicts:
        mode = mode_of[other]
        alignment = axis_alignment[other]
        opening = opening_alignment[other]
        records.append(
            {
                "candidate_key": candidate_keys[other],
                "measured_thickness": float(walls[other].thickness),
                "nominal_thickness": mode.nominal_thickness if mode.supported else None,
                "thickness_consensus_supported": mode.supported,
                "axis_alignment_status": alignment.get("status"),
                "axis_refs": [
                    item.get("axis_ref")
                    for item in alignment.get("matches") or ()
                    if item.get("axis_ref")
                ],
                "opening_alignment_status": opening.get("status"),
                "opening_segment_refs": [
                    item.get("segment_key")
                    for item in opening.get("matches") or ()
                    if item.get("segment_key")
                ],
                "relation": "direct_wall_band_conflict",
            }
        )
    return tuple(sorted(records, key=lambda item: str(item["candidate_key"])))


def _wall_network_support(
    representatives: Sequence[int],
    walls: Sequence[WallLeaf],
    geometries: Sequence[_WallGeometry],
    candidate_keys: Mapping[int, str],
    *,
    excluded_indexes: Sequence[int] = (),
) -> dict[int, Mapping[str, Any]]:
    """识别具有非共线连接的物理墙带组件。

    墙厚投票与此证据无关：节点只是已通过双线墙带语法的候选，
    边只由墙带接触产生。共线碎段可将证据沿组件传递，但组件内
    至少必须有一处非共线连接；两个互不相连的长柜双线因此不会
    互相完成墙身身份。
    """

    excluded = set(excluded_indexes)
    eligible = sorted(set(representatives).difference(excluded))
    adjacency: dict[int, set[int]] = {index: set() for index in eligible}
    non_collinear_edges: set[tuple[int, int]] = set()
    for position, left in enumerate(eligible):
        for right in eligible[position + 1 :]:
            if not wall_bands_join(walls[left], walls[right]):
                continue
            adjacency[left].add(right)
            adjacency[right].add(left)
            if abs(_dot(geometries[left].axis, geometries[right].axis)) < PARALLEL_COSINE:
                non_collinear_edges.add((left, right))

    support: dict[int, Mapping[str, Any]] = {}
    remaining = set(eligible)
    while remaining:
        start = min(remaining)
        remaining.remove(start)
        stack = [start]
        component: list[int] = []
        while stack:
            current = stack.pop()
            component.append(current)
            linked = adjacency[current].intersection(remaining)
            remaining.difference_update(linked)
            stack.extend(sorted(linked, reverse=True))
        members = set(component)
        junctions = sorted(
            (
                (left, right)
                for left, right in non_collinear_edges
                if left in members and right in members
            ),
            key=lambda edge: (
                candidate_keys[edge[0]],
                candidate_keys[edge[1]],
            ),
        )
        resolved = bool(junctions)
        first_junction = junctions[0] if junctions else None
        for index in component:
            direct_neighbors = sorted(
                candidate_keys[other]
                for other in adjacency[index]
                if tuple(sorted((index, other))) in non_collinear_edges
            )
            support[index] = {
                "status": (
                    "resolved_non_collinear_wall_network_component"
                    if resolved
                    else "missing_non_collinear_wall_network_component"
                ),
                "basis": "physical_wall_band_topology",
                "component_candidate_count": len(component),
                "non_collinear_junction_count": len(junctions),
                "direct_non_collinear_neighbor_keys": direct_neighbors,
                "supporting_junction_candidate_keys": (
                    [
                        candidate_keys[first_junction[0]],
                        candidate_keys[first_junction[1]],
                    ]
                    if first_junction is not None
                    else []
                ),
            }
    for index in excluded:
        if index not in representatives:
            continue
        support[index] = {
            "status": "excluded_opening_cut_primary_face",
            "basis": "physical_wall_band_topology",
            "component_candidate_count": 0,
            "non_collinear_junction_count": 0,
            "direct_non_collinear_neighbor_keys": [],
            "supporting_junction_candidate_keys": [],
        }
    return support


def _unique_opening_identity_segments(
    representatives: Sequence[int],
    opening_alignment: Mapping[int, Mapping[str, Any]],
    *,
    excluded_indexes: Sequence[int] = (),
    tie_tolerance: float,
) -> dict[int, tuple[str, ...]]:
    """返回在本作用域内只能稳定支持一道墙的洞口切线。"""

    excluded = set(excluded_indexes)
    scores_by_segment: dict[str, dict[int, float]] = {}
    for index in representatives:
        if index in excluded:
            continue
        for match in opening_alignment[index].get("matches") or ():
            segment_key = str(match.get("segment_key") or "").strip()
            score = match.get("normalized_centerline_distance")
            if not segment_key or not isinstance(score, (int, float)):
                continue
            previous = scores_by_segment.setdefault(segment_key, {}).get(index)
            if previous is None or float(score) < previous:
                scores_by_segment[segment_key][index] = float(score)

    supported: dict[int, list[str]] = {}
    for segment_key in sorted(scores_by_segment):
        scores = scores_by_segment[segment_key]
        best = min(scores.values())
        winners = [
            index
            for index, score in scores.items()
            if score - best <= tie_tolerance
        ]
        if len(winners) == 1:
            supported.setdefault(winners[0], []).append(segment_key)
    return {
        index: tuple(sorted(segment_keys))
        for index, segment_keys in supported.items()
    }


def _identity_support_record(
    index: int,
    wall_network_support: Mapping[int, Mapping[str, Any]],
    axis_alignment: Mapping[int, Mapping[str, Any]],
    unique_opening_identity_segments: Mapping[int, Sequence[str]],
) -> Mapping[str, Any]:
    network = dict(wall_network_support[index])
    named_axis = axis_alignment[index].get("status") == "resolved_unique_named_axis"
    opening_segments = tuple(unique_opening_identity_segments.get(index, ()))
    qualifying_bases: list[str] = []
    if named_axis:
        qualifying_bases.append("unique_named_axis_centerline")
    if opening_segments:
        qualifying_bases.append("unique_opening_cut_centerline")
    if network.get("status") == "resolved_non_collinear_wall_network_component":
        qualifying_bases.append("non_collinear_wall_network_component")
    return {
        "status": (
            "resolved_independent_wall_identity_evidence"
            if qualifying_bases
            else "missing_independent_wall_identity_evidence"
        ),
        "basis": "independent_wall_identity_evidence_gate",
        "qualifying_bases": qualifying_bases,
        "unique_named_axis_centerline": named_axis,
        "unique_opening_cut_segment_keys": list(opening_segments),
        "wall_network": network,
    }


def _build_thickness_modes(
    representatives: Sequence[int],
    geometries: Sequence[_WallGeometry],
    measured_thickness: Mapping[int, float],
    candidate_keys: Mapping[int, str],
    conflict_neighbors: Mapping[int, set[int]],
    config: WallResolverConfig,
    *,
    excluded_support_indexes: Sequence[int] = (),
) -> tuple[list[NominalThicknessMode], dict[int, NominalThicknessMode]]:
    excluded_support = set(excluded_support_indexes)
    clusters: list[list[int]] = []
    for index in sorted(representatives, key=lambda item: measured_thickness[item]):
        if clusters and _thickness_cluster_accepts(
            clusters[-1] + [index], measured_thickness, config
        ):
            clusters[-1].append(index)
        else:
            clusters.append([index])

    modes: list[NominalThicknessMode] = []
    mode_of: dict[int, NominalThicknessMode] = {}
    for cluster in clusters:
        eligible_cluster = [
            index for index in cluster if index not in excluded_support
        ]
        sites = _conflict_sites(eligible_cluster, conflict_neighbors)
        site_values: list[tuple[float, float]] = []
        for indexes in sites:
            measured = statistics.median(
                measured_thickness[index] for index in indexes
            )
            weight = max(geometries[index].length for index in indexes)
            site_values.append((float(measured), weight))
        # 若整个厚度簇都被独立反证排除，仍保留测量中位值供
        # 审计，但 independent_support 为 0，不得据此升格。
        nominal_values = site_values or [
            (measured_thickness[index], geometries[index].length)
            for index in cluster
        ]
        nominal = round(_weighted_median(nominal_values), 3)
        mode = NominalThicknessMode(
            nominal_thickness=nominal,
            measured_min=min(measured_thickness[index] for index in cluster),
            measured_max=max(measured_thickness[index] for index in cluster),
            candidate_indexes=tuple(sorted(cluster)),
            candidate_keys=tuple(sorted(candidate_keys[index] for index in cluster)),
            independent_support=len(site_values),
            support_length=round(sum(weight for _value, weight in site_values), 3),
            supported=len(site_values) >= config.minimum_independent_mode_support,
        )
        modes.append(mode)
        for index in cluster:
            mode_of[index] = mode
    return modes, mode_of


def _thickness_cluster_accepts(
    indexes: Sequence[int],
    measured_thickness: Mapping[int, float],
    config: WallResolverConfig,
) -> bool:
    values = [measured_thickness[index] for index in indexes]
    center = float(statistics.median(values))
    return all(
        abs(value - center) <= _thickness_tolerance(value, center, config)
        for value in values
    )


def _weighted_median(values: Sequence[tuple[float, float]]) -> float:
    ordered = sorted(values)
    total = sum(weight for _value, weight in ordered)
    halfway = total / 2.0
    cumulative = 0.0
    for position, (value, weight) in enumerate(ordered):
        cumulative += weight
        if math.isclose(cumulative, halfway) and position + 1 < len(ordered):
            return (value + ordered[position + 1][0]) / 2.0
        if cumulative >= halfway:
            return value
    return ordered[-1][0]


def _candidate_quality(
    index: int,
    walls: Sequence[WallLeaf],
    geometries: Sequence[_WallGeometry],
    axes: Sequence[Mapping[str, Any]] = (),
    config: WallResolverConfig | None = None,
) -> tuple[Any, ...]:
    geometry = geometries[index]
    axis_faces = (
        _axis_face_count(geometry, axes, config)
        if axes and config is not None
        else 0
    )
    return (
        -axis_faces,
        geometry.length,
        len(geometry.primary_face_keys),
        len(geometry.primary_face_refs),
        len(walls[index].evidence_refs),
        tuple(sorted(geometry.primary_face_keys)),
        tuple(sorted(geometry.primary_face_refs)),
        geometry.thickness,
        geometry.midpoint,
        geometry.start,
        geometry.end,
    )


def _primary_face_midpoints(
    wall: _WallGeometry,
) -> tuple[tuple[float, float], tuple[float, float]]:
    half = wall.thickness / 2.0
    shift = (wall.normal[0] * half, wall.normal[1] * half)
    mid = wall.midpoint
    return (
        (mid[0] + shift[0], mid[1] + shift[1]),
        (mid[0] - shift[0], mid[1] - shift[1]),
    )


def _axis_face_count(
    wall: _WallGeometry,
    axes: Sequence[Mapping[str, Any]],
    config: WallResolverConfig,
) -> int:
    """主键面与具名轴中线法向重合的条数。对几何，不对图层名。"""

    if not axes:
        return 0
    angle_cosine = math.cos(math.radians(config.angle_tolerance_degrees))
    faces = _primary_face_midpoints(wall)
    count = 0
    for face in faces:
        for axis in axes:
            start = axis.get("start")
            end = axis.get("end")
            direction = axis.get("direction")
            if not (
                isinstance(start, tuple)
                and isinstance(end, tuple)
                and isinstance(direction, tuple)
            ):
                continue
            if abs(_dot(wall.axis, direction)) < angle_cosine:
                continue
            if _axis_wall_overlap_ratio(wall, start, end, direction) < (
                config.axis_min_overlap_ratio
            ):
                continue
            normal = (-direction[1], direction[0])
            distance = abs(_dot(_sub(face, start), normal))
            tolerance = max(
                config.absolute_distance_tolerance,
                config.axis_center_tolerance_ratio * wall.thickness,
            )
            if distance <= tolerance:
                count += 1
                break
    return count


def _axis_used_as_primary_face(
    wall: _WallGeometry,
    axes: Sequence[Mapping[str, Any]],
    config: WallResolverConfig,
) -> bool:
    alignment = _axis_alignment(wall, axes, config)
    if alignment["status"] in {
        "resolved_unique_named_axis",
        "ambiguous_multiple_named_axes",
    }:
        return False
    return _axis_face_count(wall, axes, config) > 0


def _dashed_primary_face(wall: WallLeaf) -> bool:
    source = wall.source if isinstance(wall.source, Mapping) else {}
    for side in ("left", "right"):
        face = source.get(side)
        if not isinstance(face, Mapping):
            continue
        if face.get("stroke") == KIND_DASHED:
            return True
        if line_kind(str(face.get("linetype") or "")) == KIND_DASHED:
            return True
    return False


def _seated_door_hinges(
    doors: Sequence[Mapping[str, Any]],
    *,
    expected_view_ref: str | None,
    expected_frame_ref: str | None,
) -> tuple[tuple[float, float], ...]:
    """已入座门的铰点。不读 mark / 文字中心。无号摆不在这份输入里。"""

    found: list[tuple[float, float]] = []
    seen: set[tuple[float, float]] = set()
    for item in doors:
        if not isinstance(item, Mapping):
            continue
        identity = item.get("identity")
        identity = identity if isinstance(identity, Mapping) else {}
        geometry = item.get("opening_geometry")
        if not isinstance(geometry, Mapping):
            geometry = identity.get("opening_geometry")
        if not isinstance(geometry, Mapping):
            geometry = item
        geometry_status = _first_text(
            item.get("geometry_status"),
            identity.get("geometry_status"),
            geometry.get("geometry_status"),
        )
        if geometry_status and geometry_status != "resolved":
            continue
        view = _first_ref(
            item.get("view_ref"),
            identity.get("view_ref"),
            geometry.get("view_ref"),
        )
        frame = _first_ref(
            item.get("coordinate_frame_ref"),
            identity.get("coordinate_frame_ref"),
            geometry.get("coordinate_frame_ref"),
        )
        if expected_view_ref is not None and view != expected_view_ref:
            continue
        if expected_frame_ref is not None and frame != expected_frame_ref:
            continue
        if _opening_symbol_kind(item, identity, geometry) != "door_swing":
            continue
        points: list[tuple[float, float]] = []
        hinge = _point2(geometry.get("hinge")) or _point2(identity.get("hinge"))
        if hinge is not None:
            points.append(hinge)
        raw_hinges = geometry.get("hinges")
        if isinstance(raw_hinges, Sequence) and not isinstance(
            raw_hinges, (str, bytes)
        ):
            for value in raw_hinges:
                point = _point2(value)
                if point is not None:
                    points.append(point)
        paired = geometry.get("paired_leaf")
        if isinstance(paired, Mapping):
            paired_hinge = _point2(paired.get("hinge"))
            if paired_hinge is not None:
                points.append(paired_hinge)
        for point in points:
            key = (round(point[0], 6), round(point[1], 6))
            if key in seen:
                continue
            seen.add(key)
            found.append(point)
    return tuple(found)


def _sash_on_consensus_axis_band(
    wall: _WallGeometry,
    mode: NominalThicknessMode,
    axis_alignment: Mapping[str, Any],
    hinges: Sequence[tuple[float, float]],
    config: WallResolverConfig,
) -> bool:
    """门联窗扇线画在墙面上：共识厚双线骑轴且已入座铰在带内，不得一票否决。"""

    if not mode.supported:
        return False
    if axis_alignment.get("status") != "resolved_unique_named_axis":
        return False
    if len(wall.primary_face_keys) < 2 and len(wall.primary_face_refs) < 2:
        return False
    half = wall.thickness / 2.0 + config.absolute_thickness_tolerance
    for hinge in hinges:
        if abs(_dot(_sub(hinge, wall.start), wall.normal)) <= half:
            return True
    return False


def _opening_cut_remnant(
    wall: _WallGeometry,
    opening_alignment: Mapping[str, Any],
    config: WallResolverConfig,
) -> bool:
    for match in opening_alignment.get("matches") or ():
        try:
            overlap = float(match.get("opening_overlap_ratio") or 0.0)
        except (TypeError, ValueError):
            continue
        if overlap < 0.80:
            continue
        start = match.get("start")
        end = match.get("end")
        if not (
            isinstance(start, Sequence)
            and isinstance(end, Sequence)
            and not isinstance(start, (str, bytes))
            and not isinstance(end, (str, bytes))
            and len(start) >= 2
            and len(end) >= 2
        ):
            continue
        width = math.hypot(
            float(end[0]) - float(start[0]),
            float(end[1]) - float(start[1]),
        )
        if wall.length <= width + 2.0 * config.absolute_thickness_tolerance:
            return True
    return False


def _short_opening_conflict_remnant(
    wall: _WallGeometry,
    source: WallLeaf,
) -> bool:
    cap = millimeters_to_native(MIN_LENGTH * 1.75, source.unit_context())
    if cap is None:
        return False
    return wall.length <= cap


def _unique_supported_thickness_indexes(
    representatives: Sequence[int],
    walls: Sequence[WallLeaf],
    geometries: Sequence[_WallGeometry],
    conflict_neighbors: Mapping[int, set[int]],
    mode_of: Mapping[int, NominalThicknessMode],
    wall_network_support: Mapping[int, Mapping[str, Any]],
    *,
    axis_selected: set[int],
    support_exclusions: set[int],
    axes: Sequence[Mapping[str, Any]],
    config: WallResolverConfig,
) -> set[int]:
    """轴面清完后，组内恰有一个已 supported 厚峰且有墙网则选它。"""

    chosen: set[int] = set()
    seen: set[frozenset[int]] = set()
    for index in representatives:
        if index in support_exclusions or not conflict_neighbors[index]:
            continue
        local = frozenset(
            item
            for item in {index, *conflict_neighbors[index]}
            if item not in support_exclusions
        )
        if len(local) < 1 or local in seen:
            continue
        seen.add(local)
        if local.intersection(axis_selected):
            continue
        clusters: list[list[int]] = []
        for item in sorted(local):
            mode = mode_of[item]
            if not mode.supported:
                continue
            if (
                wall_network_support[item].get("status")
                != "resolved_non_collinear_wall_network_component"
            ):
                continue
            placed = False
            for cluster in clusters:
                sample = mode_of[cluster[0]].nominal_thickness
                if abs(mode.nominal_thickness - sample) <= _thickness_tolerance(
                    mode.nominal_thickness, sample, config
                ):
                    cluster.append(item)
                    placed = True
                    break
            if not placed:
                clusters.append([item])
        if len(clusters) != 1:
            continue
        winner = max(
            clusters[0],
            key=lambda item: _candidate_quality(
                item, walls, geometries, axes, config
            ),
        )
        chosen.add(winner)
    return chosen


def _reject_finish_or_offset_faces(
    decisions: dict[int, WallLeafDecision],
    walls: Sequence[WallLeaf],
    geometries: Sequence[_WallGeometry],
    representatives: Sequence[int],
    candidate_keys: Mapping[int, str],
    config: WallResolverConfig,
    scope: str,
    scoped_axes: Sequence[Mapping[str, Any]],
    scoped_openings: Sequence[_OpeningCutSegment],
) -> None:
    selected = {
        index
        for index in representatives
        if decisions.get(index) is not None and decisions[index].status == SELECTED
    }
    keep_bases = {
        "ambiguous:page_view_thickness_consensus_without_"
        "independent_wall_identity_evidence",
        "ambiguous:insufficient_independent_thickness_support",
    }
    for index in representatives:
        decision = decisions.get(index)
        if decision is None or decision.status != AMBIGUOUS:
            continue
        if decision.basis not in keep_bases:
            continue
        host = _offset_host_of(index, selected, geometries, config)
        if host is None:
            continue
        decisions[index] = _decision(
            index,
            walls,
            status=REJECTED,
            nominal=decision.nominal_thickness,
            basis="rejected:finish_or_offset_face",
            scope_id=scope,
            conflicts=(host,),
            axis_alignment=_axis_alignment(geometries[index], scoped_axes, config),
            opening_alignment=_opening_alignment(
                geometries[index], scoped_openings, config
            ),
            identity_support=decision.identity_support,
            alternatives=(
                {
                    "candidate_key": candidate_keys[host],
                    "relation": "finish_or_offset_of_selected",
                    "status": SELECTED,
                },
            ),
        )


def _offset_host_of(
    index: int,
    selected: set[int],
    geometries: Sequence[_WallGeometry],
    config: WallResolverConfig,
) -> int | None:
    wall = geometries[index]
    for host_index in sorted(selected):
        host = geometries[host_index]
        if not _near_parallel(wall, host, config):
            continue
        shared_keys = wall.primary_face_keys.intersection(host.primary_face_keys)
        shared_refs = wall.primary_face_refs.intersection(host.primary_face_refs)
        shares_face = bool(shared_keys) or (
            not wall.primary_face_keys and bool(shared_refs)
        )
        if not shares_face and not _faces_coincide(wall, host, config):
            continue
        if _parallel_overlap_ratio(wall, host) < config.conflict_longitudinal_overlap_ratio:
            continue
        if wall.thickness <= host.thickness + config.absolute_thickness_tolerance:
            continue
        return host_index
    return None


def _faces_coincide(
    left: _WallGeometry,
    right: _WallGeometry,
    config: WallResolverConfig,
) -> bool:
    tolerance = max(
        config.absolute_distance_tolerance,
        config.relative_distance_tolerance * max(left.thickness, right.thickness),
    )
    for face in _primary_face_midpoints(left):
        for other in _primary_face_midpoints(right):
            if _distance(face, other) <= tolerance:
                return True
    return False


def _are_near_duplicates(
    left: _WallGeometry,
    right: _WallGeometry,
    config: WallResolverConfig,
) -> bool:
    if not _near_parallel(left, right, config):
        return False
    if abs(left.thickness - right.thickness) > _thickness_tolerance(
        left.thickness, right.thickness, config
    ):
        return False
    tolerance = _distance_tolerance(left, right, config)
    if _maximum_axis_distance(left, right) > tolerance:
        return False
    return _band_intersection_ratio(left, right) >= config.duplicate_overlap_ratio


def _are_conflicting_bands(
    left: _WallGeometry,
    right: _WallGeometry,
    config: WallResolverConfig,
) -> bool:
    if not _near_parallel(left, right, config):
        return False
    band_overlap = _band_intersection_ratio(left, right)
    if left.primary_face_keys.intersection(right.primary_face_keys):
        normal_distance = _maximum_axis_distance(left, right)
        spatial_tolerance = (
            (left.thickness + right.thickness) / 2.0
            + _distance_tolerance(left, right, config)
        )
        return (
            _parallel_overlap_ratio(left, right)
            >= config.conflict_longitudinal_overlap_ratio
            and normal_distance <= spatial_tolerance
        )
    return band_overlap >= config.conflict_band_overlap_ratio


def _wall_geometry(wall: WallLeaf) -> _WallGeometry:
    start, end = wall.centerline
    vector = _sub(end, start)
    length = math.hypot(vector[0], vector[1])
    if length <= 1e-9:
        raise ValueError("wall centerline must have non-zero length")
    axis = (vector[0] / length, vector[1] / length)
    if axis[0] < 0.0 or (abs(axis[0]) <= 1e-12 and axis[1] < 0.0):
        start, end = end, start
        axis = (-axis[0], -axis[1])
    normal = (-axis[1], axis[0])
    return _WallGeometry(
        start=start,
        end=end,
        midpoint=((start[0] + end[0]) / 2.0, (start[1] + end[1]) / 2.0),
        axis=axis,
        normal=normal,
        length=length,
        thickness=float(wall.thickness),
        primary_face_refs=frozenset(
            wall.primary_face_refs or _primary_face_refs(wall.source)
        ),
        primary_face_keys=frozenset(
            wall.primary_face_keys or _primary_face_keys(wall.source)
        ),
    )


def _primary_face_refs(source: Mapping[str, Any]) -> set[str]:
    refs: set[str] = set()
    explicit = source.get("primary_face_refs")
    if isinstance(explicit, Sequence) and not isinstance(explicit, (str, bytes)):
        refs.update(str(value) for value in explicit if str(value or "").strip())
    for side in ("left", "right"):
        face = source.get(side)
        if not isinstance(face, Mapping):
            continue
        for key in ("source_record_id", "cad_entity_id", "entity_id", "occurrence_id"):
            value = str(face.get(key) or "").strip()
            if value:
                refs.add(value)
                break
    return refs


def _primary_face_keys(source: Mapping[str, Any]) -> set[str]:
    explicit = source.get("primary_face_keys")
    if not isinstance(explicit, Sequence) or isinstance(explicit, (str, bytes)):
        return set()
    return {str(value) for value in explicit if str(value or "").strip()}


def _stable_wall_key(wall: WallLeaf) -> str:
    endpoints = sorted(
        tuple(round(float(value), 6) for value in point)
        for point in wall.centerline
    )
    payload = {
        "centerline": endpoints,
        "measured_thickness": round(float(wall.thickness), 6),
        "primary_face_refs": sorted(
            wall.primary_face_refs or _primary_face_refs(wall.source)
        ),
        "primary_face_keys": sorted(
            wall.primary_face_keys or _primary_face_keys(wall.source)
        ),
        "evidence_refs": sorted(wall.evidence_refs),
    }
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return f"wall-leaf-local:{hashlib.sha256(encoded).hexdigest()[:24]}"


def _normalise_named_axes(
    axes: Sequence[Mapping[str, Any]],
) -> tuple[Mapping[str, Any], ...]:
    """只接收本视图已具名且有明确线段的轴证据。"""

    found: dict[tuple[Any, ...], Mapping[str, Any]] = {}
    for item in axes:
        label = str(item.get("label") or "").strip()
        label_state = str(item.get("label_state") or "").strip()
        start = _point2(item.get("start"))
        end = _point2(item.get("end"))
        if not label or not label_state or start is None or end is None:
            continue
        vector = _sub(end, start)
        length = math.hypot(vector[0], vector[1])
        if length <= 1e-9:
            continue
        direction = (vector[0] / length, vector[1] / length)
        if direction[0] < 0.0 or (
            abs(direction[0]) <= 1e-12 and direction[1] < 0.0
        ):
            start, end = end, start
            direction = (-direction[0], -direction[1])
        endpoints = tuple(
            sorted(
                (
                    tuple(round(value, 6) for value in start),
                    tuple(round(value, 6) for value in end),
                )
            )
        )
        axis_ref = str(item.get("axis_ref") or "").strip()
        if not axis_ref:
            payload = {
                "view_ref": item.get("view_ref"),
                "coordinate_frame_ref": item.get("coordinate_frame_ref"),
                "label": label,
                "endpoints": endpoints,
            }
            encoded = json.dumps(
                payload,
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            ).encode("utf-8")
            axis_ref = "named-axis-local:" + hashlib.sha256(encoded).hexdigest()[:24]
        key = (
            axis_ref,
            label,
            label_state,
            endpoints,
            str(item.get("view_ref") or ""),
            str(item.get("coordinate_frame_ref") or ""),
        )
        found[key] = {
            "axis_ref": axis_ref,
            "label": label,
            "label_state": label_state,
            "start": start,
            "end": end,
            "direction": direction,
            "length": length,
            "view_ref": item.get("view_ref"),
            "coordinate_frame_ref": item.get("coordinate_frame_ref"),
            "source_entity_refs": sorted(
                {
                    str(ref)
                    for ref in item.get("source_entity_refs") or ()
                    if str(ref or "").strip()
                }
            ),
        }
    return tuple(found[key] for key in sorted(found, key=str))


def _axis_alignment(
    wall: _WallGeometry,
    axes: Sequence[Mapping[str, Any]],
    config: WallResolverConfig,
) -> Mapping[str, Any]:
    tolerance = max(
        config.absolute_distance_tolerance,
        config.axis_center_tolerance_ratio * wall.thickness,
    )
    matches: list[Mapping[str, Any]] = []
    angle_cosine = math.cos(math.radians(config.angle_tolerance_degrees))
    for axis in axes:
        start = axis.get("start")
        end = axis.get("end")
        direction = axis.get("direction")
        if not (
            isinstance(start, tuple)
            and isinstance(end, tuple)
            and isinstance(direction, tuple)
        ):
            continue
        if abs(_dot(wall.axis, direction)) < angle_cosine:
            continue
        normal = (-direction[1], direction[0])
        distance = abs(_dot(_sub(wall.midpoint, start), normal))
        if distance > tolerance:
            continue
        overlap_ratio = _axis_wall_overlap_ratio(wall, start, end, direction)
        if overlap_ratio < config.axis_min_overlap_ratio:
            continue
        matches.append(
            {
                "axis_ref": axis.get("axis_ref"),
                "label": axis.get("label"),
                "label_state": axis.get("label_state"),
                "centerline_distance": round(distance, 6),
                "centerline_tolerance": round(tolerance, 6),
                "wall_overlap_ratio": round(overlap_ratio, 6),
                "view_ref": axis.get("view_ref"),
                "coordinate_frame_ref": axis.get("coordinate_frame_ref"),
                "source_entity_refs": list(axis.get("source_entity_refs") or ()),
            }
        )
    matches.sort(
        key=lambda item: (
            float(item.get("centerline_distance") or 0.0),
            str(item.get("axis_ref") or ""),
        )
    )
    status = (
        "missing_named_axis"
        if not matches
        else "resolved_unique_named_axis"
        if len(matches) == 1
        else "ambiguous_multiple_named_axes"
    )
    return {
        "status": status,
        "basis": "named_axis_centerline_geometric_match",
        "tolerance": round(tolerance, 6),
        "matches": matches,
    }


def _axis_wall_overlap_ratio(
    wall: _WallGeometry,
    axis_start: tuple[float, float],
    axis_end: tuple[float, float],
    direction: tuple[float, float],
) -> float:
    wall_span = sorted((_dot(wall.start, direction), _dot(wall.end, direction)))
    axis_span = sorted((_dot(axis_start, direction), _dot(axis_end, direction)))
    overlap = max(
        0.0,
        min(wall_span[1], axis_span[1]) - max(wall_span[0], axis_span[0]),
    )
    length = wall_span[1] - wall_span[0]
    return overlap / length if length > 1e-9 else 0.0


def _normalise_opening_cut_segments(
    openings: Sequence[Mapping[str, Any]],
    *,
    expected_view_ref: str | None,
    expected_frame_ref: str | None,
) -> tuple[_OpeningCutSegment, ...]:
    """只收已解析的门径向线/窗扇线，并严格限制 view/frame。

    本函数同时接受规则层 ``opening_geometry`` 和 L6 拓扑规范形式。
    它故意不读 ``mark``/``center``：文字只能给填充物身份，不能选墙。
    当调用方给出明确作用域时，缺失作用域的洞口也不能参与，
    防止同坐标的其他平面或坐标框架串入。
    """

    collected: dict[tuple[Any, ...], dict[str, Any]] = {}
    for item in openings:
        if not isinstance(item, Mapping):
            continue
        identity = item.get("identity")
        identity = identity if isinstance(identity, Mapping) else {}
        geometry = item.get("opening_geometry")
        if not isinstance(geometry, Mapping):
            geometry = identity.get("opening_geometry")
        if not isinstance(geometry, Mapping):
            geometry = item

        geometry_status = _first_text(
            item.get("geometry_status"),
            identity.get("geometry_status"),
            geometry.get("geometry_status"),
        )
        if geometry_status and geometry_status != "resolved":
            continue
        view = _first_ref(
            item.get("view_ref"),
            identity.get("view_ref"),
            geometry.get("view_ref"),
        )
        frame = _first_ref(
            item.get("coordinate_frame_ref"),
            identity.get("coordinate_frame_ref"),
            geometry.get("coordinate_frame_ref"),
        )
        if expected_view_ref is not None and view != expected_view_ref:
            continue
        if expected_frame_ref is not None and frame != expected_frame_ref:
            continue

        symbol_kind = _opening_symbol_kind(item, identity, geometry)
        raw_segments: list[tuple[str, tuple[float, float], tuple[float, float]]] = []
        explicit = geometry.get("cut_segments")
        if isinstance(explicit, Sequence) and not isinstance(explicit, (str, bytes)):
            for segment in explicit:
                if not isinstance(segment, Mapping):
                    continue
                role = _first_text(segment.get("role"))
                if role not in {"door_radial", "window_sash"}:
                    continue
                start = _point2(segment.get("start"))
                end = _point2(segment.get("end"))
                if start is not None and end is not None:
                    raw_segments.append((role, start, end))

        if not raw_segments and symbol_kind == "door_swing":
            hinge = _point2(geometry.get("hinge")) or _point2(
                identity.get("hinge")
            )
            endpoints: list[tuple[float, float]] = []
            radial_ends = geometry.get("radial_ends")
            if isinstance(radial_ends, Sequence) and not isinstance(
                radial_ends, (str, bytes)
            ):
                endpoints.extend(
                    point
                    for value in radial_ends
                    if (point := _point2(value)) is not None
                )
            for source, key in (
                (geometry, "leaf_end"),
                (geometry, "swing_end"),
                (identity, "leaf_end"),
                (identity, "swing_end"),
            ):
                point = _point2(source.get(key))
                if point is not None:
                    endpoints.append(point)
            for segment_key in ("leaf_segment", "swing_segment"):
                segment = geometry.get(segment_key)
                if isinstance(segment, Mapping):
                    point = _point2(segment.get("end"))
                    if point is not None:
                        endpoints.append(point)
            if hinge is not None:
                for endpoint in _unique_points(endpoints):
                    raw_segments.append(("door_radial", hinge, endpoint))
        elif not raw_segments and symbol_kind == "window_sash":
            start = _point2(geometry.get("start")) or _point2(identity.get("start"))
            end = _point2(geometry.get("end")) or _point2(identity.get("end"))
            if start is not None and end is not None:
                raw_segments.append(("window_sash", start, end))

        # 显式 cut_segments 只有在已标明解析成功或具有合法符号类型时才可信。
        if symbol_kind is None and geometry_status != "resolved":
            continue
        refs = _opening_evidence_refs(item, identity, geometry)
        primary_face_keys = _opening_wall_face_keys(item, identity, geometry)
        for role, raw_start, raw_end in raw_segments:
            if _distance(raw_start, raw_end) <= 1e-9:
                continue
            start, end = sorted((raw_start, raw_end))
            vector = _sub(end, start)
            length = math.hypot(vector[0], vector[1])
            axis = (vector[0] / length, vector[1] / length)
            endpoints = tuple(
                tuple(round(number, 6) for number in point) for point in (start, end)
            )
            key = (role, endpoints, view or "", frame or "")
            existing = collected.get(key)
            if existing is None:
                collected[key] = {
                    "role": role,
                    "start": start,
                    "end": end,
                    "axis": axis,
                    "length": length,
                    "view_ref": view,
                    "coordinate_frame_ref": frame,
                    "source_entity_refs": set(refs),
                    "primary_face_keys": set(primary_face_keys),
                }
            else:
                existing["source_entity_refs"].update(refs)
                existing["primary_face_keys"].update(primary_face_keys)

    result: list[_OpeningCutSegment] = []
    for key in sorted(collected, key=str):
        item = collected[key]
        encoded = json.dumps(
            key,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        result.append(
            _OpeningCutSegment(
                segment_key="opening-cut-local:"
                + hashlib.sha256(encoded).hexdigest()[:24],
                role=str(item["role"]),
                start=item["start"],
                end=item["end"],
                axis=item["axis"],
                length=float(item["length"]),
                view_ref=item["view_ref"],
                coordinate_frame_ref=item["coordinate_frame_ref"],
                source_entity_refs=tuple(sorted(item["source_entity_refs"])),
                primary_face_keys=tuple(sorted(item["primary_face_keys"])),
            )
        )
    return tuple(result)


def _opening_symbol_kind(
    item: Mapping[str, Any],
    identity: Mapping[str, Any],
    geometry: Mapping[str, Any],
) -> str | None:
    value = _first_text(
        geometry.get("symbol_kind"),
        geometry.get("source_kind"),
        item.get("kind_hint"),
        item.get("candidate_kind"),
        identity.get("kind"),
        item.get("kind"),
    ).lower()
    if value in {"door_swing", "door_arc", "quarter_swing", "door"}:
        return "door_swing"
    if value in {"window_sash", "window_leaf", "window"}:
        return "window_sash"
    return None


def _opening_evidence_refs(*items: Mapping[str, Any]) -> tuple[str, ...]:
    refs: set[str] = set()
    for item in items:
        for key in (
            "source_record_id",
            "occurrence_id",
            "cad_object_ref",
            "geometry_ref",
        ):
            value = _clean_ref(item.get(key))
            if value:
                refs.add(value)
        for key in (
            "source_entity_refs",
            "source_record_ids",
            "occurrence_ids",
            "geometry_refs",
            "evidence_refs",
        ):
            values = item.get(key)
            if isinstance(values, Sequence) and not isinstance(values, (str, bytes)):
                for value in values:
                    if isinstance(value, Mapping):
                        refs.update(_opening_evidence_refs(value))
                    elif (ref := _clean_ref(value)) is not None:
                        refs.add(ref)
            elif isinstance(values, Mapping):
                refs.update(_opening_evidence_refs(values))
            elif (ref := _clean_ref(values)) is not None:
                refs.add(ref)
    return tuple(sorted(refs))


def _opening_wall_face_keys(*items: Mapping[str, Any]) -> tuple[str, ...]:
    """将开启符号成员换成与墙面相同的实例级线段键。"""

    keys: set[str] = set()
    for item in items:
        members = item.get("member_pairs")
        if not isinstance(members, Sequence) or isinstance(members, (str, bytes)):
            continue
        for member in members:
            if not isinstance(member, Mapping):
                continue
            key = wall_face_physical_key(member)
            if key is not None:
                keys.add(key)
    return tuple(sorted(keys))


def _opening_alignment(
    wall: _WallGeometry,
    segments: Sequence[_OpeningCutSegment],
    config: WallResolverConfig,
) -> Mapping[str, Any]:
    """查找与墙轴平行、纵向相交且落在本候选自身墙厚内的切线。"""

    angle_cosine = math.cos(math.radians(config.angle_tolerance_degrees))
    normal_tolerance = config.opening_center_tolerance_ratio * wall.thickness
    matches: list[Mapping[str, Any]] = []
    excluded_circular_segments: list[Mapping[str, Any]] = []
    wall_span = (0.0, wall.length)
    for segment in segments:
        shared_face_keys = sorted(
            wall.primary_face_keys.intersection(segment.primary_face_keys)
        )
        # 两边都有 source+occurrence+端点时，严禁退回块定义
        # source；否则同一定义的多个插入实例会互相误杀。
        shared_face_refs = (
            []
            if wall.primary_face_keys and segment.primary_face_keys
            else sorted(
                wall.primary_face_refs.intersection(segment.source_entity_refs)
            )
        )
        if shared_face_keys or shared_face_refs:
            # 窗扇或门径向线若本身就被 parallel_pairs 当成了某个墙面，
            # 它不能再回过头证明该墙带，否则会形成循环证据。
            excluded_circular_segments.append(
                {
                    "segment_key": segment.segment_key,
                    "role": segment.role,
                    "shared_primary_face_refs": shared_face_refs,
                    "shared_primary_face_keys": shared_face_keys,
                    "match_basis": (
                        "physical_face_instance_key"
                        if shared_face_keys
                        else "legacy_source_ref_without_complete_instance_key"
                    ),
                }
            )
            continue
        cosine = abs(_dot(wall.axis, segment.axis))
        if cosine < angle_cosine:
            continue
        distances = (
            abs(_dot(_sub(segment.start, wall.start), wall.normal)),
            abs(_dot(_sub(segment.end, wall.start), wall.normal)),
        )
        centerline_distance = max(distances)
        if centerline_distance > normal_tolerance:
            continue
        opening_span = sorted(
            (
                _dot(_sub(segment.start, wall.start), wall.axis),
                _dot(_sub(segment.end, wall.start), wall.axis),
            )
        )
        projected_length = opening_span[1] - opening_span[0]
        if projected_length <= 1e-9:
            continue
        overlap = max(
            0.0,
            min(wall_span[1], opening_span[1])
            - max(wall_span[0], opening_span[0]),
        )
        overlap_ratio = overlap / projected_length
        if overlap_ratio < config.opening_min_overlap_ratio:
            continue
        matches.append(
            {
                "segment_key": segment.segment_key,
                "role": segment.role,
                "start": list(segment.start),
                "end": list(segment.end),
                "orientation_cosine": round(cosine, 9),
                "centerline_distance": round(centerline_distance, 6),
                "centerline_tolerance": round(normal_tolerance, 6),
                "normalized_centerline_distance": round(
                    centerline_distance / normal_tolerance, 9
                ),
                "opening_overlap_ratio": round(overlap_ratio, 9),
                "view_ref": segment.view_ref,
                "coordinate_frame_ref": segment.coordinate_frame_ref,
                "source_entity_refs": list(segment.source_entity_refs),
            }
        )
    matches.sort(
        key=lambda item: (
            float(item.get("normalized_centerline_distance") or 0.0),
            str(item.get("segment_key") or ""),
        )
    )
    return {
        "status": (
            "matched_opening_cut_segments"
            if matches
            else "missing_opening_cut_match"
        ),
        "basis": "opening_cut_centerline_geometric_match",
        "normal_tolerance_basis": "candidate_measured_thickness_ratio",
        "normal_tolerance_ratio": config.opening_center_tolerance_ratio,
        "matches": matches,
        "excluded_circular_segments": excluded_circular_segments,
    }


def _opening_selected_indexes(
    representatives: Sequence[int],
    conflict_neighbors: Mapping[int, set[int]],
    opening_alignment: Mapping[int, Mapping[str, Any]],
    *,
    axis_selected: set[int],
    tie_tolerance: float,
) -> tuple[set[int], dict[int, str]]:
    """将切线只用于未被唯一具名轴线解决的直接局部冲突。"""

    blocked_by_axis = set(axis_selected)
    for index in axis_selected:
        blocked_by_axis.update(conflict_neighbors.get(index, ()))
    available = set(representatives).difference(blocked_by_axis)
    local_groups = {
        frozenset({index, *conflict_neighbors[index]}.intersection(available))
        for index in representatives
        if index in available and conflict_neighbors[index]
    }
    local_groups = {group for group in local_groups if len(group) >= 2}

    proposals: set[int] = set()
    statuses: dict[int, str] = {}
    for group in sorted(local_groups, key=lambda value: tuple(sorted(value))):
        winner, status = _opening_local_winner(
            group,
            opening_alignment,
            tie_tolerance=tie_tolerance,
        )
        for index in group:
            statuses[index] = _stronger_opening_status(statuses.get(index), status)
        if winner is not None:
            proposals.add(winner)

    # 链式冲突中，两个局部组可能提议互相冲突的候选。这时不用
    # 局部组遍历顺序破平，两者都保留未决。
    conflicting_proposals = {
        index
        for index in proposals
        if conflict_neighbors[index].intersection(proposals)
    }
    if conflicting_proposals:
        for index in conflicting_proposals:
            statuses[index] = "conflicting_winners"
            for other in conflict_neighbors[index].intersection(proposals):
                statuses[other] = "conflicting_winners"
    return proposals.difference(conflicting_proposals), statuses


def _opening_local_winner(
    indexes: frozenset[int],
    opening_alignment: Mapping[int, Mapping[str, Any]],
    *,
    tie_tolerance: float,
) -> tuple[int | None, str]:
    matches_by_segment: dict[str, dict[int, float]] = {}
    for index in indexes:
        for match in opening_alignment[index].get("matches") or ():
            segment_key = str(match.get("segment_key") or "")
            score = match.get("normalized_centerline_distance")
            if not segment_key or not isinstance(score, (int, float)):
                continue
            previous = matches_by_segment.setdefault(segment_key, {}).get(index)
            if previous is None or float(score) < previous:
                matches_by_segment[segment_key][index] = float(score)
    if not matches_by_segment:
        return None, "no_match"

    winners: set[int] = set()
    equivalent = False
    for scores in matches_by_segment.values():
        best = min(scores.values())
        centered = {
            index
            for index, score in scores.items()
            if score - best <= tie_tolerance
        }
        if len(centered) != 1:
            equivalent = True
            continue
        winners.update(centered)
    if equivalent:
        return None, "equivalent_best"
    if len(winners) == 1:
        return next(iter(winners)), "unique_best"
    if len(winners) > 1:
        return None, "conflicting_winners"
    return None, "no_match"


def _stronger_opening_status(current: str | None, new: str) -> str:
    priority = {
        "no_match": 0,
        "unique_best": 1,
        "conflicting_winners": 2,
        "equivalent_best": 3,
    }
    if current is None or priority.get(new, 0) > priority.get(current, 0):
        return new
    return current


def _unique_points(
    points: Sequence[tuple[float, float]],
) -> tuple[tuple[float, float], ...]:
    found: dict[tuple[float, float], tuple[float, float]] = {}
    for point in points:
        key = (round(point[0], 6), round(point[1], 6))
        found.setdefault(key, point)
    return tuple(found[key] for key in sorted(found))


def _first_text(*values: Any) -> str:
    return next((str(value).strip() for value in values if str(value or "").strip()), "")


def _first_ref(*values: Any) -> str | None:
    return next((ref for value in values if (ref := _clean_ref(value)) is not None), None)


def _clean_ref(value: Any) -> str | None:
    text = str(value or "").strip()
    return text or None


def _distance(
    left: tuple[float, float],
    right: tuple[float, float],
) -> float:
    return math.hypot(left[0] - right[0], left[1] - right[1])


def _point2(value: Any) -> tuple[float, float] | None:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return None
    if len(value) < 2:
        return None
    try:
        point = (float(value[0]), float(value[1]))
    except (TypeError, ValueError):
        return None
    return point if all(math.isfinite(number) for number in point) else None


def _duplicate_components(
    indexes: Sequence[int],
    compatible: Callable[[int, int], bool],
) -> tuple[list[tuple[int, ...]], list[tuple[int, ...]]]:
    """把真等价 clique 与非传递近重复链分开。

    两类都走连通块代表制：块内用 ``_candidate_quality`` 选代表，其余
    ``rejected:near_duplicate``。质量键不含输入顺序。
    """

    adjacency: dict[int, set[int]] = {index: set() for index in indexes}
    ordered = sorted(indexes)
    for position, left in enumerate(ordered):
        for right in ordered[position + 1 :]:
            if compatible(left, right):
                adjacency[left].add(right)
                adjacency[right].add(left)

    remaining = set(ordered)
    components: list[tuple[int, ...]] = []
    while remaining:
        start = min(remaining)
        remaining.remove(start)
        stack = [start]
        component: list[int] = []
        while stack:
            current = stack.pop()
            component.append(current)
            linked = adjacency[current].intersection(remaining)
            remaining.difference_update(linked)
            stack.extend(sorted(linked, reverse=True))
        components.append(tuple(sorted(component)))

    cliques: list[tuple[int, ...]] = []
    nontransitive: list[tuple[int, ...]] = []
    for component in components:
        complete = all(
            right in adjacency[left]
            for position, left in enumerate(component)
            for right in component[position + 1 :]
        )
        (cliques if complete else nontransitive).append(component)
    return cliques, nontransitive


def _conflict_sites(
    indexes: Sequence[int],
    conflict_neighbors: Mapping[int, set[int]],
) -> list[tuple[int, ...]]:
    """同一厚度峰内，相互桥接的多线带只能作为一个独立投票位点。"""

    allowed = set(indexes)
    remaining = set(indexes)
    sites: list[tuple[int, ...]] = []
    while remaining:
        start = min(remaining)
        remaining.remove(start)
        stack = [start]
        site: list[int] = []
        while stack:
            current = stack.pop()
            site.append(current)
            linked = conflict_neighbors[current].intersection(allowed, remaining)
            remaining.difference_update(linked)
            stack.extend(linked)
        sites.append(tuple(sorted(site)))
    return sites


def _near_parallel(
    left: _WallGeometry,
    right: _WallGeometry,
    config: WallResolverConfig,
) -> bool:
    cosine = abs(_dot(left.axis, right.axis))
    return cosine >= math.cos(math.radians(config.angle_tolerance_degrees))


def _parallel_overlap_ratio(left: _WallGeometry, right: _WallGeometry) -> float:
    """用两条轴线的角平分方向计算对称的纵向重叠比。"""

    right_axis = right.axis
    if _dot(left.axis, right_axis) < 0.0:
        right_axis = (-right_axis[0], -right_axis[1])
    combined = (left.axis[0] + right_axis[0], left.axis[1] + right_axis[1])
    length = math.hypot(combined[0], combined[1])
    axis = left.axis if length <= 1e-12 else (combined[0] / length, combined[1] / length)
    left_span = sorted((_dot(left.start, axis), _dot(left.end, axis)))
    right_span = sorted((_dot(right.start, axis), _dot(right.end, axis)))
    overlap = max(0.0, min(left_span[1], right_span[1]) - max(left_span[0], right_span[0]))
    smaller = min(left_span[1] - left_span[0], right_span[1] - right_span[0])
    return overlap / smaller if smaller > 1e-9 else 0.0


def _band_intersection_ratio(left: _WallGeometry, right: _WallGeometry) -> float:
    """墙带交集面积占较小墙带面积的比例，对输入顺序不敏感。"""

    intersection = _convex_intersection(_band_polygon(left), _band_polygon(right))
    area = abs(_polygon_area(intersection))
    smaller = min(left.length * left.thickness, right.length * right.thickness)
    return area / smaller if smaller > 1e-9 else 0.0


def _band_polygon(geometry: _WallGeometry) -> list[tuple[float, float]]:
    half = geometry.thickness / 2.0
    shift = (geometry.normal[0] * half, geometry.normal[1] * half)
    return [
        (geometry.start[0] + shift[0], geometry.start[1] + shift[1]),
        (geometry.end[0] + shift[0], geometry.end[1] + shift[1]),
        (geometry.end[0] - shift[0], geometry.end[1] - shift[1]),
        (geometry.start[0] - shift[0], geometry.start[1] - shift[1]),
    ]


def _convex_intersection(
    subject: Sequence[tuple[float, float]],
    clip: Sequence[tuple[float, float]],
) -> list[tuple[float, float]]:
    output = list(subject)
    orientation = 1.0 if _polygon_area(clip) >= 0.0 else -1.0
    for edge_start, edge_end in zip(clip, (*clip[1:], clip[0])):
        if not output:
            break
        points = output
        output = []
        previous = points[-1]
        previous_inside = _inside_clip(previous, edge_start, edge_end, orientation)
        for current in points:
            current_inside = _inside_clip(current, edge_start, edge_end, orientation)
            if current_inside != previous_inside:
                output.append(_line_intersection(previous, current, edge_start, edge_end))
            if current_inside:
                output.append(current)
            previous = current
            previous_inside = current_inside
    return output


def _inside_clip(
    point: tuple[float, float],
    edge_start: tuple[float, float],
    edge_end: tuple[float, float],
    orientation: float,
) -> bool:
    return orientation * _cross(_sub(edge_end, edge_start), _sub(point, edge_start)) >= -1e-9


def _line_intersection(
    first_start: tuple[float, float],
    first_end: tuple[float, float],
    second_start: tuple[float, float],
    second_end: tuple[float, float],
) -> tuple[float, float]:
    first = _sub(first_end, first_start)
    second = _sub(second_end, second_start)
    denominator = _cross(first, second)
    if abs(denominator) <= 1e-12:
        return first_end
    offset = _sub(second_start, first_start)
    parameter = _cross(offset, second) / denominator
    return (
        first_start[0] + parameter * first[0],
        first_start[1] + parameter * first[1],
    )


def _polygon_area(points: Sequence[tuple[float, float]]) -> float:
    if len(points) < 3:
        return 0.0
    return 0.5 * sum(
        left[0] * right[1] - right[0] * left[1]
        for left, right in zip(points, (*points[1:], points[0]))
    )


def _maximum_axis_distance(left: _WallGeometry, right: _WallGeometry) -> float:
    distances = [
        abs(_dot(_sub(point, left.start), left.normal))
        for point in (right.start, right.end)
    ]
    distances.extend(
        abs(_dot(_sub(point, right.start), right.normal))
        for point in (left.start, left.end)
    )
    return max(distances)


def _distance_tolerance(
    left: _WallGeometry,
    right: _WallGeometry,
    config: WallResolverConfig,
) -> float:
    return max(
        config.absolute_distance_tolerance,
        config.relative_distance_tolerance * min(left.thickness, right.thickness),
    )


def _thickness_tolerance(
    left: float,
    right: float,
    config: WallResolverConfig,
) -> float:
    return max(
        config.absolute_thickness_tolerance,
        config.relative_thickness_tolerance * max(abs(left), abs(right)),
    )


def _sub(
    left: tuple[float, float],
    right: tuple[float, float],
) -> tuple[float, float]:
    return left[0] - right[0], left[1] - right[1]


def _dot(left: tuple[float, float], right: tuple[float, float]) -> float:
    return left[0] * right[0] + left[1] * right[1]


def _cross(left: tuple[float, float], right: tuple[float, float]) -> float:
    return left[0] * right[1] - left[1] * right[0]


__all__ = [
    "AMBIGUOUS",
    "REJECTED",
    "SELECTED",
    "NominalThicknessMode",
    "WallLeafDecision",
    "WallResolution",
    "WallResolverConfig",
    "resolve_wall_leaves",
]
