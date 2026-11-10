"""Relayout the VueFlow canvas as the real build_project data path."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path


REPO = Path(__file__).resolve().parents[1]
DEFAULT_DOC_DEST = REPO / "docs" / "cad-ir-hierarchical-progress-laid-out-2026-08-15.json"
NOW = "2026-08-15T01:40:00Z"
COL_W = 400
ROW_H = 236
NODE_W = 268
NODE_H = 148
ORIGIN_X = 80
ORIGIN_Y = 48

# 按数据流通：第一行是主管线，下面只挂这一步产出的细节。不再按 L0–L8 分列。
PLACE: dict[str, tuple[int, int]] = {
    "architecture": (0, 0),
    "dual-channel-architecture": (0, 1),
    "sdk-decision": (0, 2),
    "evidence-policy": (0, 3),
    "detail-schema-contract": (0, 4),
    "issue-schema-versions": (0, 5),
    "dwg-import": (1, 0),
    "detail-artifact-catalog": (1, 1),
    "detail-libredwg-facts": (2, 0),
    "detail-objectarx-facts": (2, 1),
    "l1-source-registry": (3, 0),
    "detail-source-identities": (3, 1),
    "detail-source-readiness": (3, 2),
    "detail-source-graph": (3, 3),
    "issue-engine-variants": (3, 4),
    "issue-source-opaque": (3, 5),
    "l2-document-graph": (4, 0),
    "detail-drawing-directory": (4, 1),
    "detail-sheet-titleblock": (4, 2),
    "detail-view-region": (4, 3),
    "detail-table-cell": (4, 4),
    "detail-annotation-reference": (4, 5),
    "detail-document-query": (4, 6),
    "detail-s0-frames": (5, 0),
    "detail-rect-hotspot": (5, 1),
    "detail-sheet-packages": (6, 0),
    "detail-title-block-ladder": (6, 1),
    "l2-evidence-index": (7, 0),
    "reading-knowledge": (8, 0),
    "detail-llm-provider": (8, 1),
    "detail-llm-parallel": (8, 2),
    "llm-boundary": (8, 3),
    "detail-project-datums": (8, 4),
    "detail-structured-tables": (8, 5),
    "detail-note-rules": (8, 6),
    "detail-pingfa": (8, 7),
    "detail-scope-binding": (8, 8),
    "issue-note-scope": (8, 9),
    "llm-semantic-task": (8, 10),
    "detail-production-llm": (8, 11),
    "issue-llmtaskrunner": (8, 12),
    "l3-spatial-backbone": (9, 0),
    "detail-project-building": (9, 1),
    "detail-level-storey": (9, 2),
    "detail-grid-system": (9, 3),
    "detail-view-placement": (9, 4),
    "issue-level-baseline": (9, 5),
    "detail-tch-axis": (9, 6),
    "detail-tch-drawingindex": (9, 7),
    "detail-tch-dimension": (9, 8),
    "detail-tch-north": (9, 9),
    "issue-tch-arrow": (9, 10),
    "l4-observations": (10, 0),
    "detail-sheet-observations": (10, 1),
    "detail-table-field-observations": (10, 2),
    "detail-column-candidates": (10, 3),
    "detail-pile-candidates": (10, 4),
    "detail-pilecap-candidates": (10, 5),
    "detail-beam-slab-observations": (10, 6),
    "detail-dimension-leader-relations": (10, 7),
    "detail-edgeminer-loops": (10, 8),
    "issue-label-ambiguity": (10, 9),
    "l5-assertion-resolution": (11, 0),
    "detail-evidence-builder": (11, 1),
    "detail-assertion-builder": (11, 2),
    "detail-conflict-retention": (11, 3),
    "detail-property-selection": (11, 4),
    "detail-human-decision-tools": (11, 5),
    "detail-human-decision-application": (11, 6),
    "l6-building-model": (12, 0),
    "recognition": (12, 1),
    "column-loop": (12, 2),
    "foundation-loop": (12, 3),
    "detail-column-type": (12, 4),
    "detail-column-run-segment": (12, 5),
    "detail-pile-instance": (12, 6),
    "detail-pilecap-instance": (12, 7),
    "detail-object-completeness": (12, 8),
    "beam-slab-wall": (12, 9),
    "detail-beam-object": (12, 10),
    "detail-slab-object": (12, 11),
    "detail-wall-opening-object": (12, 12),
    "reconstruction": (13, 0),
    "detail-profile": (13, 1),
    "detail-placement": (13, 2),
    "detail-parametric-geometry": (13, 3),
    "detail-building-dsl": (13, 4),
    "detail-glb-artifact": (13, 5),
    "issue-vertical-parameters": (13, 6),
    "ifc-exchange": (13, 7),
    "detail-ifc-brep-step": (13, 8),
    "l8-context-query": (14, 0),
    "detail-object-cards": (14, 1),
    "detail-evidence-cards": (14, 2),
    "detail-query-catalog": (14, 3),
    "detail-context-access": (14, 4),
    "reference-store": (15, 0),
    "production-build": (15, 1),
    "acceptance": (15, 2),
    "detail-single-entrypoint": (15, 3),
    "detail-object-indexes": (15, 4),
    "detail-relation-graph": (15, 5),
    "detail-project-sqlite": (15, 6),
    "detail-llm-cache": (15, 7),
    "detail-incremental": (15, 8),
    "issue-storage-mc": (15, 9),
    "detail-multi-sample": (15, 10),
    "detail-validation-deferred": (15, 11),
}

SPINE: list[tuple[str, str, str]] = [
    ("architecture", "dwg-import", "开始读图"),
    ("dwg-import", "detail-libredwg-facts", "DWG 制品"),
    ("detail-libredwg-facts", "l1-source-registry", "原始事实"),
    ("l1-source-registry", "l2-document-graph", "source_records"),
    ("l2-document-graph", "detail-s0-frames", "文档图"),
    ("detail-s0-frames", "detail-sheet-packages", "图框"),
    ("detail-sheet-packages", "l2-evidence-index", "12 页包装"),
    ("l2-evidence-index", "reading-knowledge", "evidence/"),
    ("reading-knowledge", "l3-spatial-backbone", "knowledge/"),
    ("l3-spatial-backbone", "l4-observations", "轴网+标高"),
    ("l4-observations", "l5-assertion-resolution", "29 候选组"),
    ("l5-assertion-resolution", "l6-building-model", "PropertySelection"),
    ("l6-building-model", "reconstruction", "42 对象"),
    ("reconstruction", "l8-context-query", "几何+对象"),
    ("l8-context-query", "reference-store", "卡片+查询"),
    ("reference-store", "production-build", "outputs/测试图"),
    ("production-build", "acceptance", "单样本已过"),
]


def xy(col: int, row: int) -> dict[str, float]:
    return {"x": float(ORIGIN_X + col * COL_W), "y": float(ORIGIN_Y + row * ROW_H)}


def build_edges() -> list[dict]:
    edges: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for source, target, label in SPINE:
        if source not in PLACE or target not in PLACE:
            raise SystemExit(f"spine endpoint missing: {source} → {target}")
        seen.add((source, target))
        edges.append(make_edge(source, target, label, True))

    columns: dict[int, list[tuple[int, str]]] = {}
    for node_id, (col, row) in PLACE.items():
        columns.setdefault(col, []).append((row, node_id))
    for items in columns.values():
        items.sort()
        for (_, source), (_, target) in zip(items, items[1:]):
            if (source, target) in seen:
                continue
            seen.add((source, target))
            edges.append(make_edge(source, target, "", False))
    return edges


def make_edge(source: str, target: str, label: str, animated: bool) -> dict:
    edge = {
        "id": f"flow-{source}__{target}",
        "source": source,
        "target": target,
        "type": "bezier",
    }
    if label:
        edge["label"] = label
    if animated:
        edge["animated"] = True
    return edge


def ensure_evidence_index(by_id: dict[str, dict]) -> None:
    if "l2-evidence-index" in by_id:
        return
    by_id["l2-evidence-index"] = {
        "id": "l2-evidence-index",
        "type": "progress",
        "position": {"x": 0, "y": 0},
        "width": NODE_W,
        "height": NODE_H,
        "data": {
            "title": "图页证据索引",
            "description": "按图页编成 evidence/，供空间骨架和观察候选引用。切页包装之后、文字知识之前。",
            "kind": "feature",
            "status": "done",
            "owner": "",
            "progress": 100,
            "problem": "",
            "dependencies": "cdm_ir/evidence/、outputs/测试图/evidence/",
            "updatedAt": NOW,
        },
    }


def _paths_from_env_or_argv(argv: list[str] | None = None) -> tuple[Path, list[Path]]:
    parser = argparse.ArgumentParser(description="Relayout the VueFlow progress canvas.")
    parser.add_argument("--src", type=Path, default=os.environ.get("CDM_IR_PROGRESS_SRC"))
    parser.add_argument(
        "--dest",
        action="append",
        type=Path,
        dest="dests",
        help="Repeatable. Also reads CDM_IR_PROGRESS_DESTS (colon-separated).",
    )
    args = parser.parse_args(argv)
    src = args.src
    if src is None:
        raise SystemExit("set CDM_IR_PROGRESS_SRC or pass --src")
    src = Path(src)
    dests = list(args.dests or [])
    env_dests = [
        Path(item) for item in (os.environ.get("CDM_IR_PROGRESS_DESTS") or "").split(":") if item
    ]
    if not dests and env_dests:
        dests = env_dests
    if not dests:
        dests = [src, DEFAULT_DOC_DEST]
    return src, dests


def main(argv: list[str] | None = None) -> None:
    src, dests = _paths_from_env_or_argv(argv)
    doc = json.loads(src.read_text(encoding="utf-8"))
    by_id = {item["id"]: item for item in doc["nodes"]}
    ensure_evidence_index(by_id)
    for node_id in [key for key in by_id if key.startswith("stage-")]:
        del by_id[node_id]

    missing = [node_id for node_id in PLACE if node_id not in by_id]
    extra = [node_id for node_id in by_id if node_id not in PLACE]
    if missing or extra:
        raise SystemExit(f"placement mismatch missing={missing} extra={extra}")

    architecture = by_id["architecture"]["data"]
    architecture["title"] = "数据从左到右流通"
    architecture["description"] = (
        "第一行是数据主管线，边上的字是这一步交出去的产物。"
        "下面只挂这一步自己的细节，竖线走卡片之间的空隙，不按 L0–L8 排。"
    )
    architecture["updatedAt"] = NOW

    nodes = []
    for node_id, (col, row) in PLACE.items():
        item = by_id[node_id]
        item["position"] = xy(col, row)
        item["width"] = NODE_W
        item["height"] = NODE_H
        nodes.append(item)
    doc["nodes"] = nodes
    doc["edges"] = build_edges()
    doc["viewport"] = {"x": 40, "y": 20, "zoom": 0.48}

    payload = json.dumps(doc, ensure_ascii=False, indent=2) + "\n"
    for dest in dests:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(payload, encoding="utf-8")
        print(f"wrote {dest} nodes={len(doc['nodes'])} edges={len(doc['edges'])}")


if __name__ == "__main__":
    main()
