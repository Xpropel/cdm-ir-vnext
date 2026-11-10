#!/usr/bin/env python3
"""只读汇总四套结施图的第三层漏斗：认出 → 槽位齐 → 能拉体。"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any


DRAWINGS = ("测试图", "测试图2", "测试图3", "测试图4")


def _here() -> Path:
    return Path(__file__).resolve().parent


def resolve_data_root() -> Path:
    packaged = _here().parent / "数据" / "分层产物"
    if packaged.is_dir():
        return packaged
    compiler_outputs = _here().parents[1] / "outputs"
    if compiler_outputs.is_dir():
        return compiler_outputs
    raise SystemExit("找不到四图产物目录（数据/分层产物 或 cdm-ir-compiler/outputs）")


def _load_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _iter_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def summarize_drawing(root: Path) -> dict[str, Any]:
    geometry = _load_json(root / "geometry" / "summary.json")
    model = _load_json(root / "building-model" / "summary.json")
    spatial = _load_json(root / "spatial-observations" / "summary.json")
    knowledge = _load_json(root / "knowledge" / "manifest.json")
    objects = _iter_jsonl(root / "building-model" / "building_objects.jsonl")
    geometries = _iter_jsonl(root / "geometry" / "parametric_geometries.jsonl")

    type_materials: dict[str, Counter[str]] = {}
    pile_catalog: list[dict[str, Any]] = []
    for item in objects:
        kind = str(item.get("object_type") or "")
        if kind.endswith("Type"):
            material = item.get("material") or {}
            grade = (
                material.get("strength_grade")
                if isinstance(material, dict)
                else None
            )
            type_materials.setdefault(kind, Counter())[str(grade or "missing")] += 1
        if kind == "PileType":
            pile_catalog.append(
                {
                    "marks": item.get("pile_marks") or [],
                    "designations": item.get("type_designations") or [],
                    "pile_length_m": item.get("pile_length_m"),
                    "top_elevation_m": item.get("top_elevation_m"),
                }
            )

    geom_by_class = Counter(
        str(item.get("element_class") or "unknown") for item in geometries
    )
    status_by_class: dict[str, Counter[str]] = {}
    for item in geometries:
        status_by_class.setdefault(
            str(item.get("element_class") or "unknown"), Counter()
        )[str(item.get("status") or "")] += 1

    parametric = int(geometry.get("parametric_geometries") or 0)
    parameterized = int((geometry.get("geometry_statuses") or {}).get("parameterized") or 0)
    return {
        "drawing": root.name,
        "spatial_summary": {
            "candidate_groups": spatial.get("candidate_group_count")
            or spatial.get("candidate_groups"),
            "levels": spatial.get("level_count") or spatial.get("levels"),
        },
        "knowledge_tasks": ((knowledge.get("summary") or {}).get("llm_semantic_tasks") or {}),
        "building_objects": (model.get("building_objects") or {}).get("by_type") or {},
        "completeness": model.get("completeness_statuses") or {},
        "parametric_geometries": parametric,
        "parameterized": parameterized,
        "coverage": round(parameterized / parametric, 3) if parametric else None,
        "glb_nodes": geometry.get("glb_nodes"),
        "glb_by_class": geometry.get("glb_nodes_by_element_class") or {},
        "geometry_statuses": geometry.get("geometry_statuses") or {},
        "geometries_by_class": dict(geom_by_class),
        "status_by_class": {
            key: dict(value) for key, value in sorted(status_by_class.items())
        },
        "type_materials": {
            key: dict(value) for key, value in sorted(type_materials.items())
        },
        "pile_catalog": pile_catalog,
    }


def render_markdown(rows: list[dict[str, Any]]) -> str:
    lines = [
        "# 四图第三层漏斗（只读汇总）",
        "",
        "认出的对象（L7 parametric_geometries）→ 槽位齐（parameterized / GLB）。",
        "",
        "| 图纸 | 认出 | 槽位齐 | 覆盖率 | GLB | 柱 | 梁 | 板 | 桩 | 承台 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    total_p = total_ok = 0
    for row in rows:
        glb = row.get("glb_by_class") or {}
        parametric = int(row.get("parametric_geometries") or 0)
        parameterized = int(row.get("parameterized") or 0)
        total_p += parametric
        total_ok += parameterized
        coverage = row.get("coverage")
        lines.append(
            "| {drawing} | {p} | {ok} | {cov} | {glb_n} | {col} | {beam} | {slab} | {pile} | {cap} |".format(
                drawing=row["drawing"],
                p=parametric,
                ok=parameterized,
                cov=f"{coverage:.0%}" if coverage is not None else "—",
                glb_n=row.get("glb_nodes") or 0,
                col=glb.get("column") or 0,
                beam=glb.get("beam") or 0,
                slab=glb.get("slab") or 0,
                pile=glb.get("pile") or 0,
                cap=glb.get("pile_cap") or 0,
            )
        )
    if total_p:
        lines.append(
            f"| 合计 | {total_p} | {total_ok} | {total_ok / total_p:.0%} |  |  |  |  |  |  |"
        )
    lines.extend(
        [
            "",
            "## 未成型原因（按构件类）",
            "",
        ]
    )
    for row in rows:
        lines.append(f"### {row['drawing']}")
        lines.append("")
        lines.append("| 构件 | 状态 | 数量 |")
        lines.append("| --- | --- | ---: |")
        for element, statuses in (row.get("status_by_class") or {}).items():
            for status, count in statuses.items():
                lines.append(f"| {element} | {status} | {count} |")
        lines.append("")
        materials = row.get("type_materials") or {}
        if materials:
            lines.append("类型材料：" + "；".join(
                f"{kind}={value}" for kind, value in materials.items()
            ))
            lines.append("")
        catalog = row.get("pile_catalog") or []
        if catalog:
            lines.append("桩表目录 Type：")
            for item in catalog:
                lines.append(
                    f"- marks={item['marks']} L={item['pile_length_m']} "
                    f"top={item['top_elevation_m']} {item['designations']}"
                )
            lines.append("")
    lines.extend(
        [
            "## 读法",
            "",
            "- `parameterized`：编号/截面/轴长/竖向齐，可以拉体或出 IFC。",
            "- `unresolved_axis`：轴长在，单位没换算（测试图2 已修）。",
            "- `unresolved_profile`：几何在，平法截面没绑上（无编号梁）。",
            "- `parameters_incomplete`：对象在，缺标高或编号（测试图3/4 无编号桩）。",
            "- 桩 Type 有 ZH1/ZH2 而实例 `pile_mark` 为空：表进了目录，不能浇到每根桩。",
            "",
        ]
    )
    return "\n".join(lines)


def main() -> None:
    data_root = resolve_data_root()
    rows = [summarize_drawing(data_root / name) for name in DRAWINGS if (data_root / name).is_dir()]
    payload = {"data_root": str(data_root), "drawings": rows}
    out_dir = _here() if _here().name == "分析" else data_root.parent / "分析"
    if _here().name != "分析":
        # running from tools/: write next to this file and also echo
        out_dir = _here()
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "四图漏斗.json"
    md_path = out_dir / "四图漏斗.md"
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(render_markdown(rows), encoding="utf-8")
    print(md_path.read_text(encoding="utf-8"))
    print(f"json={json_path}")
    print(f"markdown={md_path}")


if __name__ == "__main__":
    main()
