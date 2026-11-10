"""查看器轴网参考：页装配变换 + 轴盒裁剪。不改身份提取。

只读 ARCH/STRUCT 的 ``axis_extractor/assembly.json`` 与结构 ``grids.jsonl``。
该页无 resolved / resolved_subset 或缺少 tx/ty 则不发明变换（N03/N04/M01）。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable, Mapping

RESOLVED_VIEW_STATUSES = frozenset({"resolved", "resolved_subset"})
DEFAULT_PAD_MM = 2000.0
AXIS_OVERSHOOT_MM = 1200.0
EXTENT_PAD_M = 2.0
MM = 0.001


def _read_json(path: Path) -> dict:
    if not path.is_file():
        return {}
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _read_jsonl(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    rows = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def _view_tx(view: Mapping[str, Any] | None) -> dict[str, float] | None:
    if not isinstance(view, Mapping):
        return None
    if view.get("status") not in RESOLVED_VIEW_STATUSES:
        return None
    if view.get("tx") is None or view.get("ty") is None:
        return None
    scale = view.get("scale")
    if scale is None:
        scale = 1.0
    return {
        "tx": float(view["tx"]),
        "ty": float(view["ty"]),
        "scale": float(scale),
    }


def _merge_views(*assemblies: Mapping[str, Any]) -> dict[str, dict[str, float]]:
    merged: dict[str, dict[str, float]] = {}
    for assembly in assemblies:
        for drawing, view in (assembly.get("views") or {}).items():
            tx = _view_tx(view)
            if tx is not None:
                merged[str(drawing)] = tx
    return merged


def _bounds_from_grid_axes(records: Iterable[Mapping[str, Any]]) -> tuple[float, float, float, float] | None:
    xs, ys = [], []
    for rec in records:
        if rec.get("object_type") != "GridAxis":
            continue
        pos = rec.get("position")
        if pos is None:
            continue
        axis = rec.get("fixed_coordinate")
        if axis == "x":
            xs.append(float(pos))
        elif axis == "y":
            ys.append(float(pos))
    if not xs or not ys:
        return None
    return (min(xs), max(xs), min(ys), max(ys))


def _bounds_from_consensus(assembly: Mapping[str, Any]) -> tuple[float, float, float, float] | None:
    consensus = assembly.get("consensus") or {}
    xs = [float(v) for v in (consensus.get("reference_x") or ()) if v is not None]
    ys = [float(v) for v in (consensus.get("reference_y") or ()) if v is not None]
    if not xs or not ys:
        return None
    return (min(xs), max(xs), min(ys), max(ys))


class ViewerGrid:
    """一页图纸毫米 → 结构轴网参考毫米；轴盒内才画。"""

    def __init__(
        self,
        views: Mapping[str, Mapping[str, float]],
        bounds_mm: tuple[float, float, float, float],
    ):
        self.views = dict(views)
        self._bounds_mm = (
            float(bounds_mm[0]),
            float(bounds_mm[1]),
            float(bounds_mm[2]),
            float(bounds_mm[3]),
        )

    @classmethod
    def load(cls, arch_root: Path, struct_root: Path) -> "ViewerGrid":
        arch_root = Path(arch_root)
        struct_root = Path(struct_root)
        arch_asm = _read_json(arch_root / "components" / "axis_extractor" / "assembly.json")
        struct_asm = _read_json(struct_root / "components" / "axis_extractor" / "assembly.json")
        views = _merge_views(struct_asm, arch_asm)
        bounds = _bounds_from_grid_axes(
            _read_jsonl(struct_root / "spatial-observations" / "grids.jsonl")
        )
        if bounds is None:
            bounds = _bounds_from_consensus(struct_asm) or _bounds_from_consensus(arch_asm)
        if bounds is None:
            bounds = (0.0, 0.0, 0.0, 0.0)
        return cls(views, bounds)

    def to_reference_mm(self, drawing: str, x: float, y: float) -> tuple[float, float] | None:
        view = self.views.get(str(drawing or ""))
        if view is None:
            return None
        scale = float(view["scale"])
        return (scale * float(x) + float(view["tx"]), scale * float(y) + float(view["ty"]))

    def axis_bounds_mm(self) -> tuple[float, float, float, float]:
        return self._bounds_mm

    def in_region(self, x_mm: float, y_mm: float, pad_mm: float = DEFAULT_PAD_MM) -> bool:
        xmin, xmax, ymin, ymax = self._bounds_mm
        pad = float(pad_mm)
        slack = 1.0  # mm；吸收 -2000.001 这类贴边浮点
        return (
            (xmin - pad - slack) <= float(x_mm) <= (xmax + pad + slack)
            and (ymin - pad - slack) <= float(y_mm) <= (ymax + pad + slack)
        )

    def frozen_extent_m(
        self,
        offset_m: tuple[float, float] | list[float],
        *,
        overshoot_mm: float = AXIS_OVERSHOOT_MM,
        pad_m: float = EXTENT_PAD_M,
    ) -> dict[str, float]:
        xmin, xmax, ymin, ymax = self._bounds_mm
        ox, oy = float(offset_m[0]), float(offset_m[1])
        return {
            "x_min": (xmin - overshoot_mm) * MM - ox - pad_m,
            "x_max": (xmax + overshoot_mm) * MM - ox + pad_m,
            "y_min": (ymin - overshoot_mm) * MM - oy - pad_m,
            "y_max": (ymax + overshoot_mm) * MM - oy + pad_m,
        }


def storey_axis_elevations_m(*views: Any, tol: float = 1e-3) -> list[float]:
    """已落定相对层底（建筑+结构），去重。每层同时收两套高程。unresolved 不发明。"""
    values: list[float] = []
    for vs in views:
        storeys = vs.storeys if hasattr(vs, "storeys") else ()
        for storey in storeys:
            for key in ("z_arch_ffl", "z_struct_floor"):
                z = storey.get(key)
                if isinstance(z, (int, float)):
                    values.append(float(z))
    values.sort()
    out: list[float] = []
    for z in values:
        if not out or abs(z - out[-1]) > tol:
            out.append(z)
    return out
