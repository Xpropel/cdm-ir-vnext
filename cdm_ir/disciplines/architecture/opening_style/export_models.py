"""按类型号写出单一门窗 GLB。不进默认管线，不写整楼场景。

坐标：opening_bottom_left，X=宽、Y=高、Z=厚（米）。厚度只标 assumed_test。
"""

from __future__ import annotations

import json
import struct
from pathlib import Path
from typing import Any, Mapping, Sequence

from cdm_ir.core.io import write_json
from cdm_ir.disciplines.architecture.opening_style.envelope import (
    PREVIEW_STYLE_STATUSES,
    TEST_THICKNESS_MM,
)

MODEL_DIRNAME = "models"
DEFAULT_FRAME_MM = 50.0
LEAF_THICKNESS_MM = 20.0
COLORS = {
    "door_frame": (0.42, 0.28, 0.16, 1.0),
    "door_leaf": (0.55, 0.38, 0.22, 1.0),
    "window_frame": (0.45, 0.48, 0.52, 1.0),
    "window_leaf": (0.72, 0.84, 0.92, 1.0),
    "combined_frame": (0.40, 0.36, 0.32, 1.0),
    "combined_leaf": (0.68, 0.78, 0.86, 1.0),
}


def write_style_models(
    destination: str | Path,
    styles: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    folder = Path(destination)
    if folder.exists():
        for stale in folder.glob("*.glb"):
            stale.unlink()
    folder.mkdir(parents=True, exist_ok=True)
    models: list[dict[str, Any]] = []
    skipped: list[str] = []
    for style in styles:
        mark = str(style.get("mark") or "").strip()
        if not mark:
            continue
        if not style.get("preview_ready") or style.get("style_status") not in PREVIEW_STYLE_STATUSES:
            skipped.append(mark)
            continue
        parts = _parts_from_style(style)
        if not parts:
            skipped.append(mark)
            continue
        filename = f"{mark}.glb"
        path = folder / filename
        _write_glb(path, parts)
        envelope = style.get("envelope") or {}
        models.append(
            {
                "mark": mark,
                "file": filename,
                "class_hint": style.get("class_hint"),
                "style_status": style.get("style_status"),
                "width_mm": envelope.get("width_mm"),
                "height_mm": envelope.get("height_mm"),
                "thickness_mm": style.get("thickness_mm") or TEST_THICKNESS_MM,
                "thickness_status": style.get("thickness_status") or "assumed_test",
                "true_3d": False,
                "part_count": len(parts),
            }
        )
    catalog = {
        "kind": "opening_style_models",
        "true_3d": False,
        "thickness_mm": TEST_THICKNESS_MM,
        "thickness_status": "assumed_test",
        "thickness_note": "test extrusion 50mm; not section evidence",
        "sill_mm": None,
        "local_origin": "opening_bottom_left",
        "axes": {"x": "width", "y": "height", "z": "thickness"},
        "model_count": len(models),
        "skipped_marks": skipped,
        "models": models,
    }
    write_json(folder / "catalog.json", catalog)
    return catalog


def _parts_from_style(style: Mapping[str, Any]) -> list[dict[str, Any]]:
    envelope = style.get("envelope") or {}
    width_mm = _number(envelope.get("width_mm"))
    height_mm = _number(envelope.get("height_mm"))
    thickness_mm = _number(style.get("thickness_mm")) or float(TEST_THICKNESS_MM)
    if width_mm is None or height_mm is None or width_mm <= 0 or height_mm <= 0:
        return []
    hint = str(style.get("class_hint") or "window")
    frame_color = COLORS.get(f"{hint}_frame", COLORS["window_frame"])
    leaf_color = COLORS.get(f"{hint}_leaf", COLORS["window_leaf"])
    inset = _inset_mm(style)
    parts = _frame_parts(width_mm, height_mm, thickness_mm, inset, frame_color)
    frame_box = _frame_bbox(style)
    cells = [
        item
        for item in style.get("construction_parts") or ()
        if item.get("part_kind") in {"sash", "transom"} and item.get("bbox")
    ]
    if cells and frame_box is not None:
        for index, cell in enumerate(cells):
            local = _cell_local(cell["bbox"], frame_box, width_mm, height_mm)
            if local is None:
                continue
            x0, y0, x1, y1 = local
            parts.append(
                _box_part(
                    f"{cell.get('part_kind')}-{index + 1}",
                    x0,
                    y0,
                    x1,
                    y1,
                    thickness_mm,
                    leaf_color,
                    leaf=True,
                )
            )
    else:
        inner = _inner_rect(width_mm, height_mm, inset)
        if inner is not None:
            x0, y0, x1, y1 = inner
            parts.append(
                _box_part("leaf", x0, y0, x1, y1, thickness_mm, leaf_color, leaf=True)
            )
    return parts


def _inset_mm(style: Mapping[str, Any]) -> dict[str, float]:
    raw = style.get("face_inset") or {}
    values = {
        "left_mm": _number(raw.get("left_mm")),
        "right_mm": _number(raw.get("right_mm")),
        "bottom_mm": _number(raw.get("bottom_mm")),
        "top_mm": _number(raw.get("top_mm")),
    }
    if any(value is None or value < 0 for value in values.values()):
        return {
            "left_mm": DEFAULT_FRAME_MM,
            "right_mm": DEFAULT_FRAME_MM,
            "bottom_mm": DEFAULT_FRAME_MM,
            "top_mm": DEFAULT_FRAME_MM,
        }
    return {key: float(value) for key, value in values.items()}


def _frame_bbox(style: Mapping[str, Any]) -> tuple[float, float, float, float] | None:
    ref = style.get("frame_ref") or {}
    box = ref.get("bbox")
    if not isinstance(box, (list, tuple)) or len(box) < 4:
        return None
    try:
        return (float(box[0]), float(box[1]), float(box[2]), float(box[3]))
    except (TypeError, ValueError):
        return None


def _cell_local(
    bbox: Sequence[Any],
    frame: tuple[float, float, float, float],
    width_mm: float,
    height_mm: float,
) -> tuple[float, float, float, float] | None:
    if not isinstance(bbox, (list, tuple)) or len(bbox) < 4:
        return None
    try:
        x0, y0, x1, y1 = (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))
    except (TypeError, ValueError):
        return None
    local = (x0 - frame[0], y0 - frame[1], x1 - frame[0], y1 - frame[1])
    if local[2] <= local[0] or local[3] <= local[1]:
        return None
    if local[0] < -1.0 or local[1] < -1.0 or local[2] > width_mm + 1.0 or local[3] > height_mm + 1.0:
        return None
    return local


def _inner_rect(
    width_mm: float,
    height_mm: float,
    inset: Mapping[str, float],
) -> tuple[float, float, float, float] | None:
    x0 = float(inset["left_mm"])
    y0 = float(inset["bottom_mm"])
    x1 = width_mm - float(inset["right_mm"])
    y1 = height_mm - float(inset["top_mm"])
    if x1 - x0 < 1.0 or y1 - y0 < 1.0:
        return None
    return (x0, y0, x1, y1)


def _frame_parts(
    width_mm: float,
    height_mm: float,
    thickness_mm: float,
    inset: Mapping[str, float],
    color: tuple[float, float, float, float],
) -> list[dict[str, Any]]:
    left = float(inset["left_mm"])
    right = float(inset["right_mm"])
    bottom = float(inset["bottom_mm"])
    top = float(inset["top_mm"])
    parts: list[dict[str, Any]] = []
    if left > 0:
        parts.append(_box_part("frame-left", 0.0, 0.0, left, height_mm, thickness_mm, color))
    if right > 0:
        parts.append(
            _box_part("frame-right", width_mm - right, 0.0, width_mm, height_mm, thickness_mm, color)
        )
    if bottom > 0:
        parts.append(
            _box_part("frame-bottom", left, 0.0, width_mm - right, bottom, thickness_mm, color)
        )
    if top > 0:
        parts.append(
            _box_part(
                "frame-top",
                left,
                height_mm - top,
                width_mm - right,
                height_mm,
                thickness_mm,
                color,
            )
        )
    return parts


def _box_part(
    name: str,
    x0_mm: float,
    y0_mm: float,
    x1_mm: float,
    y1_mm: float,
    thickness_mm: float,
    color: tuple[float, float, float, float],
    *,
    leaf: bool = False,
) -> dict[str, Any]:
    depth = LEAF_THICKNESS_MM if leaf else thickness_mm
    z0 = (thickness_mm - depth) / 2.0 if leaf else 0.0
    z1 = z0 + depth
    return {
        "name": name,
        "color": color,
        "bounds_m": (
            x0_mm / 1000.0,
            y0_mm / 1000.0,
            z0 / 1000.0,
            x1_mm / 1000.0,
            y1_mm / 1000.0,
            z1 / 1000.0,
        ),
    }


def _write_glb(path: Path, parts: Sequence[Mapping[str, Any]]) -> None:
    binary = bytearray()
    views: list[dict[str, Any]] = []
    accessors: list[dict[str, Any]] = []
    meshes: list[dict[str, Any]] = []
    materials: list[dict[str, Any]] = []
    nodes: list[dict[str, Any]] = []
    color_index: dict[tuple[float, ...], int] = {}
    for part in parts:
        bounds = part["bounds_m"]
        positions, indices = _box_mesh(bounds)
        position_accessor = _append_positions(binary, views, accessors, positions)
        index_accessor = _append_indices(binary, views, accessors, indices)
        color = tuple(float(value) for value in part["color"])
        if color not in color_index:
            color_index[color] = len(materials)
            materials.append(
                {
                    "name": part["name"],
                    "doubleSided": True,
                    "pbrMetallicRoughness": {
                        "baseColorFactor": list(color),
                        "metallicFactor": 0.0,
                        "roughnessFactor": 0.7,
                    },
                }
            )
        meshes.append(
            {
                "name": part["name"],
                "primitives": [
                    {
                        "attributes": {"POSITION": position_accessor},
                        "indices": index_accessor,
                        "material": color_index[color],
                    }
                ],
            }
        )
        nodes.append({"name": part["name"], "mesh": len(meshes) - 1})
    gltf = {
        "asset": {"version": "2.0", "generator": "CDM-IR opening_style"},
        "scene": 0,
        "scenes": [{"nodes": list(range(len(nodes)))}],
        "nodes": nodes,
        "meshes": meshes,
        "materials": materials,
        "buffers": [{"byteLength": len(binary)}],
        "bufferViews": views,
        "accessors": accessors,
        "extras": {
            "true_3d": False,
            "thickness_status": "assumed_test",
        },
    }
    json_bytes = json.dumps(gltf, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    json_bytes += b" " * ((4 - len(json_bytes) % 4) % 4)
    binary += b"\x00" * ((4 - len(binary) % 4) % 4)
    total = 12 + 8 + len(json_bytes) + 8 + len(binary)
    with path.open("wb") as stream:
        stream.write(struct.pack("<4sII", b"glTF", 2, total))
        stream.write(struct.pack("<II", len(json_bytes), 0x4E4F534A))
        stream.write(json_bytes)
        stream.write(struct.pack("<II", len(binary), 0x004E4942))
        stream.write(binary)


def _box_mesh(bounds: Sequence[float]) -> tuple[list[tuple[float, float, float]], list[int]]:
    x0, y0, z0, x1, y1, z1 = (float(value) for value in bounds)
    positions = [
        (x0, y0, z0),
        (x1, y0, z0),
        (x1, y1, z0),
        (x0, y1, z0),
        (x0, y0, z1),
        (x1, y0, z1),
        (x1, y1, z1),
        (x0, y1, z1),
    ]
    indices = [
        0, 2, 1, 0, 3, 2,
        4, 5, 6, 4, 6, 7,
        0, 1, 5, 0, 5, 4,
        1, 2, 6, 1, 6, 5,
        2, 3, 7, 2, 7, 6,
        3, 0, 4, 3, 4, 7,
    ]
    return positions, indices


def _append_positions(
    binary: bytearray,
    views: list[dict[str, Any]],
    accessors: list[dict[str, Any]],
    positions: Sequence[Sequence[float]],
) -> int:
    _align(binary)
    offset = len(binary)
    for point in positions:
        binary.extend(struct.pack("<fff", float(point[0]), float(point[1]), float(point[2])))
    views.append({"buffer": 0, "byteOffset": offset, "byteLength": len(positions) * 12, "target": 34962})
    accessors.append(
        {
            "bufferView": len(views) - 1,
            "componentType": 5126,
            "count": len(positions),
            "type": "VEC3",
            "min": [min(point[index] for point in positions) for index in range(3)],
            "max": [max(point[index] for point in positions) for index in range(3)],
        }
    )
    return len(accessors) - 1


def _append_indices(
    binary: bytearray,
    views: list[dict[str, Any]],
    accessors: list[dict[str, Any]],
    indices: Sequence[int],
) -> int:
    _align(binary)
    offset = len(binary)
    for index in indices:
        binary.extend(struct.pack("<I", int(index)))
    views.append({"buffer": 0, "byteOffset": offset, "byteLength": len(indices) * 4, "target": 34963})
    accessors.append(
        {
            "bufferView": len(views) - 1,
            "componentType": 5125,
            "count": len(indices),
            "type": "SCALAR",
            "min": [min(indices)],
            "max": [max(indices)],
        }
    )
    return len(accessors) - 1


def _align(binary: bytearray) -> None:
    binary.extend(b"\x00" * ((4 - len(binary) % 4) % 4))


def _number(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
