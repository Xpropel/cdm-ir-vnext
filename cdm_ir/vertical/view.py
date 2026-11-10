"""页→层 / 构件挤出 z：只读 ``vertical_system``，禁止图名猜层。

页→层、层高、datum 一律来自 ``components/vertical_system/observations.json``。
查不到 ``sheet_storey_map`` 或层上相对 z 为空 → ``z_status=unresolved``，不编造。
已废止：用图名 token（「一层」「二层」「屋面」）去层高表抄 z。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

VERTICAL_REL = Path("components") / "vertical_system" / "observations.json"
Z_EVIDENCED = "evidenced"
Z_DERIVED = "derived_from_storey_map"
Z_UNRESOLVED = "unresolved"
Z_STATUSES = frozenset({Z_EVIDENCED, Z_DERIVED, Z_UNRESOLVED})


@dataclass(frozen=True)
class SheetZ:
    """一页的竖向投影。``plan_elevation_m`` 仅在非 unresolved 时有数。"""

    drawing_number: str
    storey_ids: tuple[str, ...]
    storey_ref: str | None
    storey_label: str | None
    basis: str | None
    z_status: str
    plan_elevation_m: float | None
    z_range: tuple[float | None, float | None] | None
    z_source: str | None
    evidence_refs: tuple[str, ...]
    skip_reason: str | None = None

    def as_payload(self) -> dict[str, Any]:
        payload = {
            "storey_ids": list(self.storey_ids),
            "storey_ref": self.storey_ref,
            "storey_label": self.storey_label,
            "sheet_basis": self.basis,
            "z_status": self.z_status,
            "z_source": self.z_source,
            "z_range": list(self.z_range) if self.z_range is not None else None,
            "skip_reason": self.skip_reason,
        }
        if self.z_status != Z_UNRESOLVED and self.plan_elevation_m is not None:
            payload["plan_elevation_m"] = self.plan_elevation_m
        return payload


@dataclass(frozen=True)
class MemberZ:
    """一页上柱挤出或梁/板顶标高。无证据则 z 为 null，禁止编造。"""

    drawing_number: str
    z_bottom: float | None
    z_top: float | None
    z_status: str
    storey_ref: str | None
    z_source: str | None
    evidence_refs: tuple[str, ...]
    datum_ref: str | None = None
    skip_reason: str | None = None
    storey_ids: tuple[str, ...] = ()


class VerticalSystemView:
    """一盘 ``vertical_system`` 的只读查询面。"""

    def __init__(self, payload: Mapping[str, Any]) -> None:
        self._payload = dict(payload)
        self._storeys = {
            str(item.get("storey_id") or ""): dict(item)
            for item in (payload.get("storeys") or ())
            if isinstance(item, Mapping) and item.get("storey_id")
        }
        self._sheet_map = {
            str(item.get("drawing_number") or ""): dict(item)
            for item in (payload.get("sheet_storey_map") or ())
            if isinstance(item, Mapping) and item.get("drawing_number")
        }
        self._datum = dict(payload.get("datum") or {})

    @classmethod
    def open(cls, project_root: str | Path) -> VerticalSystemView:
        path = Path(project_root).expanduser().resolve() / VERTICAL_REL
        if not path.is_file():
            return cls({})
        return cls(json.loads(path.read_text(encoding="utf-8")))

    @classmethod
    def try_open(cls, project_root: str | Path) -> VerticalSystemView | None:
        path = Path(project_root).expanduser().resolve() / VERTICAL_REL
        if not path.is_file():
            return None
        return cls(json.loads(path.read_text(encoding="utf-8")))

    @property
    def datum(self) -> dict[str, Any]:
        return dict(self._datum)

    @property
    def datum_ref(self) -> str | None:
        refs = _refs(self._datum.get("evidence_refs"))
        if refs:
            return refs[0]
        token = str(self._payload.get("source_record_id") or "").strip()
        return token or None

    @property
    def absolute_offset_m(self) -> float | None:
        """本盘 datum 的绝对偏移。仅 ``status=resolved`` 且有数时返回，禁止跨盘抄。"""

        if str(self._datum.get("status") or "") != "resolved":
            return None
        value = self._datum.get("absolute_of_zero_m")
        return float(value) if isinstance(value, (int, float)) else None

    @property
    def storeys(self) -> tuple[dict[str, Any], ...]:
        return tuple(self._storeys[key] for key in self._storeys)

    def sheet_link(self, drawing_number: str) -> dict[str, Any] | None:
        return self._sheet_map.get(str(drawing_number or ""))

    def storey(self, storey_id: str) -> dict[str, Any] | None:
        return self._storeys.get(str(storey_id or ""))

    def resolve_sheet(self, drawing_number: str) -> SheetZ:
        """按图号查表。禁止用 title 字符串匹配层名。"""

        number = str(drawing_number or "").strip()
        if not number:
            return _unresolved("", skip_reason="missing_drawing_number")
        link = self._sheet_map.get(number)
        if link is None:
            return _unresolved(number, skip_reason="sheet_not_in_map")
        storey_ids = tuple(
            str(item) for item in (link.get("storey_ids") or ()) if item
        )
        evidence = _refs(link.get("evidence_refs"))
        basis = link.get("basis")
        if not storey_ids:
            return _unresolved(
                number,
                basis=basis,
                evidence_refs=evidence,
                skip_reason="empty_storey_ids",
            )
        link_range = _numeric_range(link.get("z_range"))
        if basis == "column_ladder" and link_range is not None:
            return SheetZ(
                drawing_number=number,
                storey_ids=storey_ids,
                storey_ref=storey_ids[0] if len(storey_ids) == 1 else None,
                storey_label="通高" if len(storey_ids) > 1 else _label(
                    self._storeys.get(storey_ids[0])
                ),
                basis=basis,
                z_status=Z_EVIDENCED,
                plan_elevation_m=link_range[0],
                z_range=link_range,
                z_source="column_ladder",
                evidence_refs=evidence,
            )
        storey_id = storey_ids[0]
        storey = self._storeys.get(storey_id)
        if storey is None:
            return _unresolved(
                number,
                storey_ids=storey_ids,
                storey_ref=storey_id,
                basis=basis,
                evidence_refs=evidence,
                skip_reason="storey_missing",
            )
        evidence = _refs(list(evidence) + list(storey.get("evidence_refs") or ()))
        relative = _relative_floor(storey)
        storey_range = _nullable_range(storey.get("z_range"))
        if relative is None:
            return SheetZ(
                drawing_number=number,
                storey_ids=storey_ids,
                storey_ref=storey_id,
                storey_label=_label(storey),
                basis=basis,
                z_status=Z_UNRESOLVED,
                plan_elevation_m=None,
                z_range=storey_range,
                z_source=None,
                evidence_refs=evidence,
                skip_reason="storey_z_null",
            )
        return SheetZ(
            drawing_number=number,
            storey_ids=storey_ids,
            storey_ref=storey_id,
            storey_label=_label(storey),
            basis=basis,
            z_status=Z_DERIVED,
            plan_elevation_m=relative,
            z_range=storey_range,
            z_source="sheet_map",
            evidence_refs=evidence,
        )

    def resolve_column_span(self, drawing_number: str) -> MemberZ:
        """柱挤出：通高走柱梯；单层走 ``z_range`` 或层高表行。零高则 unresolved。"""

        sheet = self.resolve_sheet(drawing_number)
        return self._column_span_from_sheet(sheet)

    def resolve_wall_span(self, drawing_number: str) -> MemberZ:
        """墙叶挤出与单层柱同构：页→层 ``z_range``。屋顶 z 空则 unresolved，不编造。"""

        return self.resolve_column_span(drawing_number)

    def resolve_plan_top(self, drawing_number: str) -> MemberZ:
        """梁/板顶：页映射的结构楼面 / 完成面。无映射不编造。"""

        sheet = self.resolve_sheet(drawing_number)
        evidence = self._member_evidence(sheet)
        storey_ref = sheet.storey_ref or (
            sheet.storey_ids[0] if len(sheet.storey_ids) == 1 else None
        )
        if sheet.z_status == Z_UNRESOLVED or sheet.plan_elevation_m is None:
            return MemberZ(
                drawing_number=sheet.drawing_number,
                z_bottom=None,
                z_top=None,
                z_status=Z_UNRESOLVED,
                storey_ref=storey_ref,
                z_source=None,
                evidence_refs=evidence,
                datum_ref=self.datum_ref,
                skip_reason=sheet.skip_reason or "storey_z_null",
                storey_ids=sheet.storey_ids,
            )
        return MemberZ(
            drawing_number=sheet.drawing_number,
            z_bottom=None,
            z_top=float(sheet.plan_elevation_m),
            z_status=sheet.z_status,
            storey_ref=storey_ref,
            z_source=sheet.z_source,
            evidence_refs=evidence,
            datum_ref=self.datum_ref,
            storey_ids=sheet.storey_ids,
        )

    def _column_span_from_sheet(self, sheet: SheetZ) -> MemberZ:
        evidence = self._member_evidence(sheet)
        storey_ref = sheet.storey_ref or (
            sheet.storey_ids[0] if sheet.storey_ids else None
        )
        if sheet.z_status == Z_UNRESOLVED:
            return _unresolved_member(
                sheet,
                evidence=evidence,
                storey_ref=storey_ref,
                datum_ref=self.datum_ref,
                skip_reason=sheet.skip_reason or "unresolved",
            )
        if sheet.z_source == "column_ladder":
            span = _numeric_range(sheet.z_range)
            if span is None or span[1] <= span[0]:
                return _unresolved_member(
                    sheet,
                    evidence=evidence,
                    storey_ref=storey_ref,
                    datum_ref=self.datum_ref,
                    skip_reason="zero_height_scope",
                )
            return MemberZ(
                drawing_number=sheet.drawing_number,
                z_bottom=span[0],
                z_top=span[1],
                z_status=Z_EVIDENCED,
                storey_ref=storey_ref,
                z_source="column_ladder",
                evidence_refs=evidence,
                datum_ref=self.datum_ref,
                storey_ids=sheet.storey_ids,
            )
        span = _numeric_range(sheet.z_range)
        if span is None or span[1] <= span[0]:
            storey = self.storey(storey_ref) if storey_ref else None
            floor = _relative_floor(storey) if storey else None
            height = _storey_height(storey) if storey else None
            if floor is None or height is None:
                return _unresolved_member(
                    sheet,
                    evidence=evidence,
                    storey_ref=storey_ref,
                    datum_ref=self.datum_ref,
                    skip_reason="zero_height_scope",
                )
            span = (floor, round(floor + height, 6))
        if span[1] <= span[0]:
            return _unresolved_member(
                sheet,
                evidence=evidence,
                storey_ref=storey_ref,
                datum_ref=self.datum_ref,
                skip_reason="zero_height_scope",
            )
        return MemberZ(
            drawing_number=sheet.drawing_number,
            z_bottom=span[0],
            z_top=span[1],
            z_status=Z_DERIVED,
            storey_ref=storey_ref,
            z_source="sheet_map",
            evidence_refs=evidence,
            datum_ref=self.datum_ref,
            storey_ids=sheet.storey_ids,
        )

    def _member_evidence(self, sheet: SheetZ) -> tuple[str, ...]:
        refs = list(sheet.evidence_refs)
        for storey_id in sheet.storey_ids:
            refs.append(storey_id)
        datum = self.datum_ref
        if datum:
            refs.append(datum)
        return _refs(refs)


def resolve_sheet_z(project_root: str | Path, drawing_number: str) -> SheetZ:
    return VerticalSystemView.open(project_root).resolve_sheet(drawing_number)


def _relative_floor(storey: Mapping[str, Any]) -> float | None:
    """本盘相对完成面 / 结构楼面。禁止抄另一盘绝对偏移。"""

    for key in ("z_arch_ffl", "z_struct_floor"):
        value = storey.get(key)
        if isinstance(value, (int, float)):
            return float(value)
    return None


def _storey_height(storey: Mapping[str, Any]) -> float | None:
    for key in ("height_structural_m", "height_architectural_m"):
        value = storey.get(key)
        if isinstance(value, (int, float)) and float(value) > 0:
            return float(value)
    return None


def _numeric_range(raw: Any) -> tuple[float, float] | None:
    if not isinstance(raw, (list, tuple)) or len(raw) < 2:
        return None
    bottom, top = raw[0], raw[1]
    if not isinstance(bottom, (int, float)) or not isinstance(top, (int, float)):
        return None
    return (float(bottom), float(top))


def _nullable_range(raw: Any) -> tuple[float | None, float | None] | None:
    if not isinstance(raw, (list, tuple)) or len(raw) < 2:
        return None
    bottom = float(raw[0]) if isinstance(raw[0], (int, float)) else None
    top = float(raw[1]) if isinstance(raw[1], (int, float)) else None
    return (bottom, top)


def _label(storey: Mapping[str, Any] | None) -> str | None:
    if not storey:
        return None
    label = storey.get("label")
    return str(label) if label else None


def _refs(raw: Any) -> tuple[str, ...]:
    seen: list[str] = []
    for item in raw or ():
        token = str(item or "").strip()
        if token and token not in seen:
            seen.append(token)
    return tuple(seen)


def _unresolved(
    drawing_number: str,
    *,
    storey_ids: tuple[str, ...] = (),
    storey_ref: str | None = None,
    basis: Any = None,
    evidence_refs: tuple[str, ...] = (),
    skip_reason: str,
) -> SheetZ:
    return SheetZ(
        drawing_number=drawing_number,
        storey_ids=storey_ids,
        storey_ref=storey_ref,
        storey_label=None,
        basis=str(basis) if basis else None,
        z_status=Z_UNRESOLVED,
        plan_elevation_m=None,
        z_range=None,
        z_source=None,
        evidence_refs=evidence_refs,
        skip_reason=skip_reason,
    )


def _unresolved_member(
    sheet: SheetZ,
    *,
    evidence: tuple[str, ...],
    storey_ref: str | None,
    datum_ref: str | None,
    skip_reason: str,
) -> MemberZ:
    return MemberZ(
        drawing_number=sheet.drawing_number,
        z_bottom=None,
        z_top=None,
        z_status=Z_UNRESOLVED,
        storey_ref=storey_ref,
        z_source=None,
        evidence_refs=evidence,
        datum_ref=datum_ref,
        skip_reason=skip_reason,
        storey_ids=sheet.storey_ids,
    )
