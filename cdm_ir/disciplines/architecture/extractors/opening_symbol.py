"""洞口画法观察：1/4 摆与墙厚带扇线。没有编号就不是门窗身份。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from cdm_ir.disciplines.common.physical_evidence import physical_opening_key

RULE_ID = "opening_symbol"

MANIFEST = {
    "id": "opening_symbol_extractor",
    "title": "洞口画法符号",
    "discipline": "architecture",
    "grammar_layer": "gb_linework",
    "depends_on": (),
    "consumes": (),
    "emits": ("quarter_swing", "window_sash"),
    "code_paths": ("cdm_ir.disciplines.architecture.extractors.opening_symbol",),
    "overlay": "opening_symbol_overlay_items",
    "in_default_pipeline": True,
    "frozen_if_discipline": (),
    "status": "embedded",
    "entry": "identify_opening_symbols",
    "consumes_edge_types": ("mark_to_member",),
    "consumes_status_literals": ("paired", "unbound", "awaiting_opening_symbol"),
}


@dataclass(frozen=True)
class OpeningSymbol:
    """图面语法命中的洞口符号，不升格成有号门窗。"""

    kind: str
    opening: Mapping[str, Any]
    basis: str = RULE_ID

    def as_record(self) -> dict[str, Any]:
        from cdm_ir.disciplines.architecture.extractors.door import (
            _evidence_from,
            _normalized_opening_geometry,
            _opening_center,
        )

        refs = _evidence_from(self.opening)
        return {
            "kind": self.kind,
            "mark": "",
            "basis": self.basis,
            "center": _opening_center(self.opening),
            "source_record_id": refs[0] if refs else None,
            "occurrence_id": self.opening.get("occurrence_id"),
            "evidence_refs": refs,
            "opening_geometry": _normalized_opening_geometry(
                self.opening,
                symbol_kind=(
                    "door_swing" if self.kind == "quarter_swing" else "window_sash"
                ),
            ),
        }


def identify_opening_symbols(
    openings: Sequence[Mapping[str, Any]],
    *,
    used: Sequence[Mapping[str, Any]] = (),
    circles: Sequence[Mapping[str, Any]] = (),
) -> list[OpeningSymbol]:
    """只收带引用的洞口符号。已被门窗身份用过的图形不再重复。

    ``circles`` 与收集层同构：圆心+半径来自圆，直径线不是墙厚带扇线。
    不读编号，不就近。未传入圆时不额外否决（收集层仍用 CIRCLE 通道）。
    """

    from cdm_ir.disciplines.architecture.extractors.door import (
        _evidence_from,
        opening_kind,
    )
    from cdm_ir.disciplines.common.cad_ir_view import opening_is_circle_diameter

    used_ids = {id(item) for item in used}
    used_physical_keys: set[tuple[str, str]] = set()
    for item in used:
        kind = opening_kind(item)
        if kind is None:
            continue
        physical_key = physical_opening_key(item, kind=kind)
        if physical_key is not None:
            used_physical_keys.add((kind, physical_key))
    found: list[OpeningSymbol] = []
    seen: set[tuple[Any, ...]] = set()
    for opening in openings:
        if id(opening) in used_ids:
            continue
        if opening.get("requires_type_mark"):
            # 弱射线座位只能参与全局一对一门号匹配；无号时不形成物理洞口，
            # 也不会进入墙身消歧使用的 opening geometry。
            continue
        kind = opening_kind(opening)
        if kind is None:
            continue
        if circles and opening_is_circle_diameter(opening, circles):
            continue
        physical_key = physical_opening_key(opening, kind=kind)
        if physical_key is not None and (kind, physical_key) in used_physical_keys:
            continue
        refs = _evidence_from(opening)
        if not refs:
            continue
        key = (kind, physical_key)
        if key in seen:
            continue
        seen.add(key)
        found.append(
            OpeningSymbol(
                kind="quarter_swing" if kind == "door" else "window_sash",
                opening=opening,
            )
        )
    found.sort(
        key=lambda item: (
            item.kind,
            str(physical_opening_key(item.opening, kind=item.kind) or ""),
        )
    )
    return found


def preview_geometry(
    observation: Mapping[str, Any],
    *,
    sheet: Mapping[str, Any] | None = None,
) -> list[Any]:
    """给效果展示器：每个已提取洞口符号一个世界坐标矩形。不交编号。"""

    from cdm_ir.disciplines.architecture.extractors.preview import (
        opening_symbol_preview_geometry,
    )

    return opening_symbol_preview_geometry(observation, sheet=sheet)
