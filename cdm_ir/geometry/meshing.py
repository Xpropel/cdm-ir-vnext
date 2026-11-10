"""多边形截面网格生成：耳切三角剖分 + 棱柱网格 + GLB 打包。

补齐 geometry/builder.py 的能力空缺：builder 现在只会"单位盒/单位圆柱
+ 节点 scale"（rectangle/square/circle 三种 Profile），而承台闭合轮廓
（spatial/loops.py 重拼）与板胞是任意简单多边形，必须逐构件生成自己的
网格才能进 GLB。

三个公开入口：

- :func:`triangulate_polygon`：确定性耳切法（ear clipping）。支持凸/凹
  简单多边形，自动适配顶点顺/逆时针，重复点与共线点先行清理；自相交
  与带洞多边形如实拒绝（raise，带清晰信息）。
- :func:`prism_mesh`：多边形 × 拉伸高度 → 棱柱网格（底面 + 顶面 + 侧壁），
  三角形绕序保证法线朝外（底面 -Z、顶面 +Z、侧壁指向多边形外侧），
  即使当前 GLB 材质双面渲染，也为将来单面渲染留正确性余地。
- :func:`glb_bytes`：把若干 {name, positions, indices, translation,
  rotation_z, extras, material} 打成合法 GLB 二进制。glTF 结构
  （asset/scene/nodes/extras 回链字段/材质）对齐 builder._write_glb，
  区别在于每个构件携带自己的网格，而非共享单位网格 + scale。

纯 Python 零依赖（仅标准库），全部确定性，不调用 LLM。

已知局限（如实声明）：

- 带洞多边形（外环 + 内环）不支持——耳切需先做桥接切割（bridge cut）
  把洞并入外环，留待将来需要楼板开洞时实现；现在传入嵌套环无从表达，
  调用方若有洞应在上游拆分或等待本模块扩展。
- 自相交多边形不支持，检测到即 raise；上游（edgeminer 成环）产出的
  简单环不会触发。
"""

from __future__ import annotations

import json
import math
import struct
from typing import Any, Mapping, Sequence

Point2 = tuple[float, float]
Point3 = tuple[float, float, float]
Triangle = tuple[int, int, int]

#: 相对容差：坐标跨度 × RELATIVE_EPSILON 作为几何判定的长度阈值。
RELATIVE_EPSILON = 1e-9

#: 与 builder._write_glb 一致的默认结构材质。
DEFAULT_MATERIAL: dict[str, Any] = {
    "name": "structural-concrete",
    "doubleSided": True,
    "pbrMetallicRoughness": {
        "baseColorFactor": [0.68, 0.72, 0.78, 1.0],
        "metallicFactor": 0.0,
        "roughnessFactor": 0.8,
    },
}


class PolygonError(ValueError):
    """输入多边形不满足"简单多边形"前提（自相交/退化/顶点不足）。"""


# ---------------------------------------------------------------------------
# 多边形清理与校验
# ---------------------------------------------------------------------------


def signed_area(vertices: Sequence[Point2]) -> float:
    """多边形有符号面积（shoelace）：逆时针为正，顺时针为负。"""

    total = 0.0
    count = len(vertices)
    for index in range(count):
        x0, y0 = vertices[index]
        x1, y1 = vertices[(index + 1) % count]
        total += x0 * y1 - x1 * y0
    return total / 2.0


def _length_tolerance(points: Sequence[Point2]) -> float:
    extent = max(
        max(abs(p[0]) for p in points),
        max(abs(p[1]) for p in points),
        1.0,
    )
    return extent * RELATIVE_EPSILON


def _cleaned_ring(vertices: Sequence[Sequence[float]]) -> list[tuple[int, Point2]]:
    """清理输入：剔除相邻重复点、闭合重复尾点、共线中间点与共线尖刺。

    返回 (原始下标, 点) 列表，保序；清理是迭代进行的（剔除尖刺可能
    暴露新的重复/共线）。清理后不足 3 点如实 raise。
    """

    ring: list[tuple[int, Point2]] = []
    for index, raw in enumerate(vertices):
        if len(raw) < 2:
            raise PolygonError(f"顶点 {index} 维度不足：需要 (x, y)，收到 {raw!r}")
        ring.append((index, (float(raw[0]), float(raw[1]))))
    if len(ring) < 3:
        raise PolygonError(f"多边形至少需要 3 个顶点，收到 {len(ring)} 个")

    tol = _length_tolerance([point for _, point in ring])
    changed = True
    while changed and len(ring) >= 3:
        changed = False
        # 相邻重复点（含首尾闭合重复）。
        deduped: list[tuple[int, Point2]] = []
        for item in ring:
            if deduped and math.dist(deduped[-1][1], item[1]) <= tol:
                changed = True
                continue
            deduped.append(item)
        if len(deduped) >= 2 and math.dist(deduped[0][1], deduped[-1][1]) <= tol:
            deduped.pop()
            changed = True
        ring = deduped
        if len(ring) < 3:
            break
        # 共线中间点（直行）与共线尖刺（折返）：两者叉积都 ~0，一律剔除；
        # 尖刺剔除后留下的重复点由下一轮去重收敛。
        area_tol = tol * max(
            math.dist(ring[i][1], ring[(i + 1) % len(ring)][1])
            for i in range(len(ring))
        )
        kept: list[tuple[int, Point2]] = []
        for index in range(len(ring)):
            prev_point = ring[index - 1][1]
            current = ring[index][1]
            next_point = ring[(index + 1) % len(ring)][1]
            cross = (current[0] - prev_point[0]) * (next_point[1] - current[1]) - (
                current[1] - prev_point[1]
            ) * (next_point[0] - current[0])
            if abs(cross) <= area_tol:
                changed = True
                continue
            kept.append(ring[index])
        if changed:
            ring = kept

    if len(ring) < 3:
        raise PolygonError(
            "清理重复点/共线点后有效顶点不足 3 个，多边形退化，无法三角剖分"
        )
    return ring


def _segments_properly_intersect(
    a0: Point2, a1: Point2, b0: Point2, b1: Point2, tol: float
) -> bool:
    """两线段是否相交（真交叉或共线重叠），端点相触也算——用于自相交检测。"""

    def orient(p: Point2, q: Point2, r: Point2) -> float:
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

    area_tol = tol * max(math.dist(a0, a1), math.dist(b0, b1), tol)
    d1 = orient(a0, a1, b0)
    d2 = orient(a0, a1, b1)
    d3 = orient(b0, b1, a0)
    d4 = orient(b0, b1, a1)
    if ((d1 > area_tol and d2 < -area_tol) or (d1 < -area_tol and d2 > area_tol)) and (
        (d3 > area_tol and d4 < -area_tol) or (d3 < -area_tol and d4 > area_tol)
    ):
        return True

    def on_segment(p: Point2, q: Point2, r: Point2) -> bool:
        if abs(orient(p, q, r)) > area_tol:
            return False
        return (
            min(p[0], q[0]) - tol <= r[0] <= max(p[0], q[0]) + tol
            and min(p[1], q[1]) - tol <= r[1] <= max(p[1], q[1]) + tol
        )

    return (
        on_segment(a0, a1, b0)
        or on_segment(a0, a1, b1)
        or on_segment(b0, b1, a0)
        or on_segment(b0, b1, a1)
    )


def _reject_self_intersection(points: Sequence[Point2]) -> None:
    """O(n²) 非相邻边两两求交；候选多边形都是几到几十个顶点，代价可忽略。"""

    count = len(points)
    tol = _length_tolerance(points)
    for i in range(count):
        a0 = points[i]
        a1 = points[(i + 1) % count]
        for j in range(i + 1, count):
            if j == i or (j + 1) % count == i or (i + 1) % count == j:
                continue  # 相邻边共享端点，跳过
            b0 = points[j]
            b1 = points[(j + 1) % count]
            if _segments_properly_intersect(a0, a1, b0, b1, tol):
                raise PolygonError(
                    f"多边形自相交：边 {i}-{(i + 1) % count} 与边 "
                    f"{j}-{(j + 1) % count} 相交。本模块只支持简单多边形；"
                    "带洞多边形（外环+内环）也暂不支持，需要时应先做桥接切割"
                )


# ---------------------------------------------------------------------------
# 耳切三角剖分
# ---------------------------------------------------------------------------


def _point_in_triangle(p: Point2, a: Point2, b: Point2, c: Point2, area_tol: float) -> bool:
    """p 是否落在三角形 abc 内（含边界，边界视为阻挡耳朵，保守处理）。"""

    d1 = (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])
    d2 = (c[0] - b[0]) * (p[1] - b[1]) - (c[1] - b[1]) * (p[0] - b[0])
    d3 = (a[0] - c[0]) * (p[1] - c[1]) - (a[1] - c[1]) * (p[0] - c[0])
    has_negative = d1 < -area_tol or d2 < -area_tol or d3 < -area_tol
    has_positive = d1 > area_tol or d2 > area_tol or d3 > area_tol
    return not (has_negative and has_positive)


def _ear_clip(points: Sequence[Point2]) -> list[Triangle]:
    """对已清理的逆时针简单多边形做耳切，返回环内下标三角形（逆时针绕序）。"""

    remaining = list(range(len(points)))
    triangles: list[Triangle] = []
    tol = _length_tolerance(points)

    def cross_at(prev_i: int, cur_i: int, next_i: int) -> float:
        a, b, c = points[prev_i], points[cur_i], points[next_i]
        return (b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0])

    while len(remaining) > 3:
        clipped = False
        for position in range(len(remaining)):
            prev_i = remaining[position - 1]
            cur_i = remaining[position]
            next_i = remaining[(position + 1) % len(remaining)]
            a, b, c = points[prev_i], points[cur_i], points[next_i]
            area_tol = tol * max(math.dist(a, b), math.dist(b, c), math.dist(c, a))
            if cross_at(prev_i, cur_i, next_i) <= area_tol:
                continue  # 凹角或退化角不是耳朵
            blocked = False
            for other in remaining:
                if other in (prev_i, cur_i, next_i):
                    continue
                if _point_in_triangle(points[other], a, b, c, area_tol):
                    blocked = True
                    break
            if blocked:
                continue
            triangles.append((prev_i, cur_i, next_i))
            remaining.pop(position)
            clipped = True
            break
        if not clipped:
            raise PolygonError(
                "耳切失败：找不到可剪的耳朵。输入多边形可能自相交或严重退化"
            )
    triangles.append((remaining[0], remaining[1], remaining[2]))
    return triangles


def _prepare_polygon(
    vertices: Sequence[Sequence[float]],
) -> tuple[list[int], list[Point2], list[Triangle]]:
    """清理 → 统一为逆时针 → 自相交检测 → 耳切。

    返回 (原始下标序列, 逆时针环点, 环内下标三角形)。
    """

    ring = _cleaned_ring(vertices)
    points = [point for _, point in ring]
    if signed_area(points) < 0.0:
        ring.reverse()
        points.reverse()
    if abs(signed_area(points)) <= _length_tolerance(points) ** 2:
        raise PolygonError("多边形面积为零（顶点共线或退化），无法三角剖分")
    _reject_self_intersection(points)
    triangles = _ear_clip(points)
    return [index for index, _ in ring], points, triangles


def triangulate_polygon(vertices: Sequence[Sequence[float]]) -> list[Triangle]:
    """耳切法三角剖分简单多边形（凸/凹均可，顺/逆时针自动适配）。

    Args:
        vertices: 顶点序列 [(x, y), ...]。相邻重复点、闭合重复尾点、
            共线中间点会先被剔除，返回的下标引用**原始输入序列**中
            被保留的顶点。

    Returns:
        三角形下标列表，长度 = 有效顶点数 - 2；每个三角形按多边形平面
        的逆时针绕序（+Z 法线），无翻转三角形。

    Raises:
        PolygonError: 自相交、退化（有效顶点 < 3 或面积为零）时。
            带洞多边形（外环+内环）不支持——需要时应先桥接切割为
            单一简单环，本模块暂未实现（如实拒绝，留待将来）。
    """

    original_indices, _, triangles = _prepare_polygon(vertices)
    return [
        (original_indices[a], original_indices[b], original_indices[c])
        for a, b, c in triangles
    ]


# ---------------------------------------------------------------------------
# 棱柱网格
# ---------------------------------------------------------------------------


def prism_mesh(
    polygon_vertices: Sequence[Sequence[float]],
    height: float,
) -> tuple[list[Point3], list[int]]:
    """把简单多边形沿 +Z 拉伸成棱柱网格（底面 z=0，顶面 z=height）。

    Returns:
        (positions, indices)：positions 前 n 个是底面环、后 n 个是顶面环
        （n 为清理后的有效顶点数）；indices 为扁平三角形下标序列，绕序
        保证法线朝外——底面 -Z、顶面 +Z、侧壁指向多边形外侧。

    Raises:
        PolygonError: 多边形非法（同 :func:`triangulate_polygon`）。
        ValueError: height 不为正。
    """

    if not height > 0.0:
        raise ValueError(f"棱柱高度必须为正数，收到 {height!r}")
    _, points, triangles = _prepare_polygon(polygon_vertices)
    count = len(points)
    positions: list[Point3] = [(x, y, 0.0) for x, y in points]
    positions.extend((x, y, float(height)) for x, y in points)

    indices: list[int] = []
    for a, b, c in triangles:
        indices.extend((a, c, b))  # 底面：逆时针环反转 → -Z 法线
    for a, b, c in triangles:
        indices.extend((count + a, count + b, count + c))  # 顶面：+Z 法线
    for i in range(count):
        j = (i + 1) % count
        # 逆时针环的边 i→j 外法线为 (dy, -dx)，以下两个三角形与之一致
        indices.extend((i, j, count + j))
        indices.extend((i, count + j, count + i))
    return positions, indices


def mesh_volume(positions: Sequence[Sequence[float]], indices: Sequence[int]) -> float:
    """闭合网格的有符号体积（散度定理）；法线全朝外时为正。

    供测试与验证脚本校验"体积 = 面积 × 高"与法线定向，不参与打包。
    """

    total = 0.0
    for offset in range(0, len(indices), 3):
        a = positions[indices[offset]]
        b = positions[indices[offset + 1]]
        c = positions[indices[offset + 2]]
        total += (
            a[0] * (b[1] * c[2] - b[2] * c[1])
            - a[1] * (b[0] * c[2] - b[2] * c[0])
            + a[2] * (b[0] * c[1] - b[1] * c[0])
        )
    return total / 6.0


# ---------------------------------------------------------------------------
# GLB 打包（结构对齐 builder._write_glb，但支持逐构件网格）
# ---------------------------------------------------------------------------


def glb_bytes(meshes: Sequence[Mapping[str, Any]]) -> bytes:
    """把若干网格打成合法 GLB（glTF 2.0 binary）字节串。

    Args:
        meshes: 每项一个构件：
            - name: 节点/网格名（必填）
            - positions: [(x, y, z), ...]（必填）
            - indices: 扁平三角形下标序列，长度为 3 的倍数（必填）
            - translation: 节点平移 [x, y, z]（可选，默认原点）
            - rotation_z: 绕 +Z 旋转弧度（可选，默认 0，打包成四元数，
              与 builder._write_glb 的节点 rotation 做法一致）
            - extras: 节点 extras 回链字段（可选，如 parametric_geometry_ref）
            - material: glTF 材质字典（可选，默认 DEFAULT_MATERIAL；
              相同材质自动去重共享）

    Returns:
        GLB 字节串：glTF magic + version 2 + JSON chunk（空格补齐 4 对齐）
        + BIN chunk（零字节补齐 4 对齐），与 builder._write_glb 同构。
    """

    if not meshes:
        raise ValueError("meshes 为空：GLB 至少需要一个网格")

    binary = bytearray()
    buffer_views: list[dict[str, Any]] = []
    accessors: list[dict[str, Any]] = []
    gltf_meshes: list[dict[str, Any]] = []
    nodes: list[dict[str, Any]] = []
    materials: list[dict[str, Any]] = []
    material_index: dict[str, int] = {}

    for position_in_list, item in enumerate(meshes):
        name = str(item.get("name") or f"mesh-{position_in_list}")
        positions = list(item["positions"])
        indices = list(item["indices"])
        if not positions or not indices:
            raise ValueError(f"网格 {name!r} 的 positions/indices 不能为空")
        if len(indices) % 3 != 0:
            raise ValueError(
                f"网格 {name!r} 的 indices 长度 {len(indices)} 不是 3 的倍数"
            )
        if max(indices) >= len(positions) or min(indices) < 0:
            raise ValueError(f"网格 {name!r} 的 indices 越界（顶点数 {len(positions)}）")

        material = dict(item.get("material") or DEFAULT_MATERIAL)
        material_key = json.dumps(
            material, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
        if material_key not in material_index:
            material_index[material_key] = len(materials)
            materials.append(material)

        position_accessor = _append_positions(binary, buffer_views, accessors, positions)
        index_accessor = _append_indices(binary, buffer_views, accessors, indices)
        gltf_meshes.append(
            {
                "name": name,
                "primitives": [
                    {
                        "attributes": {"POSITION": position_accessor},
                        "indices": index_accessor,
                        "material": material_index[material_key],
                    }
                ],
            }
        )
        rotation = float(item.get("rotation_z") or 0.0)
        node: dict[str, Any] = {
            "name": name,
            "mesh": len(gltf_meshes) - 1,
            "translation": [float(value) for value in (item.get("translation") or (0.0, 0.0, 0.0))],
            "rotation": [0.0, 0.0, math.sin(rotation / 2.0), math.cos(rotation / 2.0)],
        }
        extras = item.get("extras")
        if extras:
            node["extras"] = dict(extras)
        nodes.append(node)

    gltf = {
        "asset": {"version": "2.0", "generator": "CDM-IR Compiler"},
        "scene": 0,
        "scenes": [{"nodes": list(range(len(nodes)))}],
        "nodes": nodes,
        "meshes": gltf_meshes,
        "materials": materials,
        "buffers": [{"byteLength": len(binary)}],
        "bufferViews": buffer_views,
        "accessors": accessors,
    }
    json_bytes = json.dumps(gltf, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    json_bytes += b" " * ((4 - len(json_bytes) % 4) % 4)
    binary += b"\x00" * ((4 - len(binary) % 4) % 4)
    total_length = 12 + 8 + len(json_bytes) + 8 + len(binary)
    output = bytearray()
    output += struct.pack("<4sII", b"glTF", 2, total_length)
    output += struct.pack("<II", len(json_bytes), 0x4E4F534A)
    output += json_bytes
    output += struct.pack("<II", len(binary), 0x004E4942)
    output += binary
    return bytes(output)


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
    views.append(
        {"buffer": 0, "byteOffset": offset, "byteLength": len(positions) * 12, "target": 34962}
    )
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
        binary.extend(struct.pack("<I", index))
    views.append(
        {"buffer": 0, "byteOffset": offset, "byteLength": len(indices) * 4, "target": 34963}
    )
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
