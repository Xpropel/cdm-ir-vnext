#!/usr/bin/env python3
"""Independent QA harness for axis-pick resolve (CH-3 / task_mtat75hh).

Loads real Ground facts from Y-7-structure and exercises handle / point /
box resolve plus red-line and regression probes. Does not talk to a running
bridge. Run after CH-2/CH-4 deliver, or as a baseline before they land:

    python3 desktop/scripts/qa_axis_pick_review.py
    python3 desktop/scripts/qa_axis_pick_review.py --json /tmp/axis-pick-review.json
    python3 desktop/scripts/qa_axis_pick_review.py --unittest

Exit 0 iff every executed check passed (skips do not fail).
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Any, Mapping

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cdm_ir.vnext.selection_resolve import (  # noqa: E402
    GROUND_POINT_TOLERANCE,
    SOURCE_GROUND,
    SelectionQuery,
    bbox_from_value,
    handles_from_value,
    resolve_selection,
)

DEFAULT_PROJECT = ROOT / ".runtime-bench/desktop-projects/Y-7-structure"
UNITTEST_MODULES = (
    "tests.test_vnext_selection_resolve",
    "tests.test_vnext_tool_envelope",
    "tests.test_vnext_tool_invoke",
    "tests.test_vnext_ground_retrieval",
)

AXIS_KINDS = frozenset({"axis_source", "axis_member", "axis_grid"})
REGRESSION_KINDS = (
    "pingfa_mark",
    "schedule_row",
    "annotation_group",
    "index_link",
)
REQUIRED_AXIS_PREVIEW = ("label", "family", "drawing_id", "fact_kind", "object_type")
OPTIONAL_AXIS_PREVIEW = ("orientation", "direction", "spacing", "unit")


def _load_facts(path: Path) -> list[dict[str, Any]]:
    facts: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            rec = json.loads(line)
            if isinstance(rec, dict):
                facts.append(rec)
    return facts


def _value(fact: Mapping[str, Any]) -> dict[str, Any]:
    raw = fact.get("value")
    return raw if isinstance(raw, dict) else {}


def _kind(fact: Mapping[str, Any]) -> str:
    return str(fact.get("fact_kind") or "")


def _drawing(fact: Mapping[str, Any]) -> str:
    value = _value(fact)
    return str(value.get("drawing_id") or fact.get("drawing_id") or "")


def _label(fact: Mapping[str, Any]) -> str:
    return str(_value(fact).get("label") or "")


def _family(fact: Mapping[str, Any]) -> str:
    return str(_value(fact).get("family") or "")


def _handle(fact: Mapping[str, Any]) -> str:
    value = _value(fact)
    handles = handles_from_value(value)
    if handles:
        return handles[0]
    cad = str(value.get("cad_entity") or "")
    if ":" in cad:
        cad = cad.rsplit(":", 1)[1]
    if "/" in cad:
        cad = cad.rsplit("/", 1)[1]
    return cad.upper()


def _box_mid(box: tuple[float, float, float, float]) -> tuple[float, float]:
    return ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0)


def _box_inflate(
    box: tuple[float, float, float, float], pad: float = 50.0,
) -> tuple[float, float, float, float]:
    return (box[0] - pad, box[1] - pad, box[2] + pad, box[3] + pad)


def _collinear_extension(
    box: tuple[float, float, float, float], offset: float = 800.0,
) -> tuple[float, float]:
    # Zero-width numeric axis: extend past ymin. Zero-height letter axis: past xmin.
    width = abs(box[2] - box[0])
    height = abs(box[3] - box[1])
    if width <= 1e-6:
        return (box[0], box[1] - offset)
    return (box[0] - offset, box[1])


def _hit_dict(hit: Any) -> dict[str, Any]:
    if hasattr(hit, "as_dict"):
        return hit.as_dict()
    return dict(hit)


def _check(
    rows: list[dict[str, Any]],
    name: str,
    passed: bool,
    *,
    detail: str = "",
    skip: bool = False,
    evidence: Any = None,
) -> None:
    rows.append({
        "name": name,
        "status": "skip" if skip else ("pass" if passed else "fail"),
        "detail": detail,
        "evidence": evidence,
    })


def _select_axis_anchors(facts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Prefer B03 numeric + letter, plus one extra drawing/family if present."""

    wanted = [
        ("B03", "numeric", "3"),
        ("B03", "letter", "A"),
        ("B03", "letter", "C"),
        ("W01", "numeric", "1"),
    ]
    by_key: dict[tuple[str, str, str], dict[str, Any]] = {}
    extra_family: dict[str, Any] | None = None
    for fact in facts:
        if _kind(fact) != "axis_source":
            continue
        box = bbox_from_value(_value(fact))
        handle = _handle(fact)
        if not box or not handle:
            continue
        key = (_drawing(fact), _family(fact), _label(fact))
        if key not in by_key:
            by_key[key] = fact
        family = _family(fact)
        if family and family not in {"numeric", "letter"} and extra_family is None:
            extra_family = fact
    anchors: list[dict[str, Any]] = []
    seen: set[str] = set()
    for key in wanted:
        fact = by_key.get(key)
        if fact is None:
            continue
        token = fact.get("record_id") or fact.get("stable_key") or ""
        if token in seen:
            continue
        seen.add(str(token))
        anchors.append(fact)
    if extra_family is not None:
        anchors.append(extra_family)
    return anchors


def _resolve(
    facts: list[dict[str, Any]],
    **query: Any,
) -> Any:
    return resolve_selection(SelectionQuery(**query), facts=facts)


def run_axis_function(facts: list[dict[str, Any]], rows: list[dict[str, Any]]) -> None:
    anchors = _select_axis_anchors(facts)
    _check(
        rows,
        "anchor.coverage",
        len(anchors) >= 3,
        detail=f"selected {len(anchors)} axis_source anchors (need ≥3 families/labels)",
        evidence=[
            {
                "label": _label(item),
                "family": _family(item),
                "drawing_id": _drawing(item),
                "handle": _handle(item),
            }
            for item in anchors
        ],
        skip=not anchors,
    )
    families = {_family(item) for item in anchors}
    extra = families - {"numeric", "letter", ""}
    _check(
        rows,
        "anchor.extra_family",
        True,
        skip=not extra,
        detail="Y-7-structure has no additional axis family beyond numeric/letter"
        if not extra
        else f"extra families: {sorted(extra)}",
    )
    for fact in anchors:
        label = _label(fact)
        family = _family(fact)
        drawing = _drawing(fact)
        handle = _handle(fact)
        box = bbox_from_value(_value(fact))
        assert box is not None
        prefix = f"axis.{drawing}.{family}.{label}"

        handle_result = _resolve(facts, handle=handle, drawing_id=drawing)
        primary = handle_result.hits[0] if handle_result.hits else None
        preview = dict(primary.preview) if primary else {}
        handle_ok = (
            handle_result.status == "ok"
            and primary is not None
            and primary.source == SOURCE_GROUND
            and primary.mapped_type == "axis"
            and preview.get("label") == label
            and preview.get("family") == family
        )
        missing_preview = [key for key in REQUIRED_AXIS_PREVIEW if not preview.get(key)]
        _check(
            rows,
            f"{prefix}.handle",
            handle_ok and not missing_preview,
            detail="handle resolve "
            + ("ok" if handle_ok else f"status={handle_result.status} miss={handle_result.miss_reason}"),
            evidence={
                "query": {"handle": handle, "drawing_id": drawing},
                "preview": preview,
                "object_revision_ref": getattr(primary, "object_revision_ref", None),
                "missing_required_preview": missing_preview,
                "optional_preview": {key: preview.get(key) for key in OPTIONAL_AXIS_PREVIEW},
            },
        )

        mid = _box_mid(box)
        point_result = _resolve(
            facts, handle=handle, drawing_id=drawing, point=mid,
        )
        point_hit = point_result.hits[0] if point_result.hits else None
        _check(
            rows,
            f"{prefix}.point_on_line",
            (
                point_result.status == "ok"
                and point_hit is not None
                and point_hit.preview.get("label") == label
            ),
            detail=f"status={point_result.status} miss={point_result.miss_reason}",
            evidence={"point": list(mid), "preview": dict(point_hit.preview) if point_hit else {}},
        )

        extension = _collinear_extension(box)
        ext_result = _resolve(
            facts, handle="DEAD01", drawing_id=drawing, point=extension,
        )
        ext_hit = ext_result.hits[0] if ext_result.hits else None
        _check(
            rows,
            f"{prefix}.point_collinear_extension",
            (
                ext_result.status == "ok"
                and ext_hit is not None
                and ext_hit.preview.get("label") == label
            ),
            detail=(
                f"status={ext_result.status} miss={ext_result.miss_reason} "
                f"tolerance={GROUND_POINT_TOLERANCE}"
            ),
            evidence={"point": list(extension), "label": getattr(ext_hit, "preview", {}).get("label") if ext_hit else None},
        )

        region = _box_inflate(box)
        box_result = _resolve(facts, bbox=region, drawing_id=drawing)
        box_labels = [
            item.preview.get("label")
            for item in box_result.hits
            if item.source == SOURCE_GROUND and item.mapped_type == "axis"
        ]
        _check(
            rows,
            f"{prefix}.box",
            box_result.status == "ok" and label in box_labels,
            detail=f"status={box_result.status} axis_labels={box_labels[:8]}",
            evidence={"bbox": list(region), "axis_labels": box_labels},
        )


def run_red_lines(facts: list[dict[str, Any]], rows: list[dict[str, Any]]) -> None:
    sample = None
    for fact in facts:
        if _kind(fact) == "axis_source" and _handle(fact) and _drawing(fact):
            sample = fact
            break
    if sample is None:
        _check(rows, "redline.ground_no_revision", False, skip=True, detail="no axis_source")
        return
    result = _resolve(facts, handle=_handle(sample), drawing_id=_drawing(sample))
    ground_hits = [item for item in result.hits if item.source == SOURCE_GROUND]
    leaked = [
        {
            "stable_key": item.stable_key,
            "object_revision_ref": item.object_revision_ref,
        }
        for item in ground_hits
        if item.object_revision_ref
    ]
    _check(
        rows,
        "redline.ground_no_revision",
        not leaked and bool(ground_hits),
        detail="ground hits must not carry object_revision_ref",
        evidence={"leaked": leaked, "ground_hits": len(ground_hits)},
    )

    same_handle = _handle(sample)
    drawings = sorted({
        _drawing(item)
        for item in facts
        if _kind(item) == "axis_source" and _handle(item) == same_handle and _drawing(item)
    })
    if len(drawings) < 2:
        _check(
            rows,
            "redline.multi_drawing_same_handle",
            True,
            skip=True,
            detail=f"handle {same_handle} only appears on {drawings}",
        )
    else:
        filtered = _resolve(facts, handle=same_handle, drawing_id=drawings[0])
        leaked_drawings = sorted({
            item.preview.get("drawing_id")
            for item in filtered.hits
            if item.preview.get("drawing_id") not in {"", drawings[0]}
        })
        _check(
            rows,
            "redline.multi_drawing_same_handle",
            not leaked_drawings and filtered.status == "ok",
            detail=f"handle {same_handle} on {drawings}; query drawing={drawings[0]}",
            evidence={"foreign_drawings": leaked_drawings, "hits": len(filtered.hits)},
        )

    # Annotation bbox click with an unmatched handle must not adopt an axis
    # via point tolerance (axis_member bboxes on Y-7 are sheet-sized).
    note = next(
        (
            item for item in facts
            if _kind(item) == "annotation_group" and bbox_from_value(_value(item))
        ),
        None,
    )
    if note is None:
        _check(rows, "redline.annotation_not_stolen_by_axis", False, skip=True, detail="no annotation bbox")
        return
    note_box = bbox_from_value(_value(note))
    assert note_box is not None
    steal = _resolve(
        facts,
        handle="DEAD01",
        drawing_id=_drawing(note) or "B03",
        point=_box_mid(note_box),
    )
    stolen_axis = [
        item.preview.get("label") or item.stable_key
        for item in steal.hits
        if item.mapped_type == "axis"
    ]
    _check(
        rows,
        "redline.annotation_not_stolen_by_axis",
        not stolen_axis,
        detail=(
            "unmatched handle near an annotation bbox must not adopt axis_member "
            f"(tolerance={GROUND_POINT_TOLERANCE})"
        ),
        evidence={
            "status": steal.status,
            "miss_reason": steal.miss_reason,
            "stolen_axis": stolen_axis[:6],
            "mapped_types": [item.mapped_type for item in steal.hits[:8]],
        },
    )


def run_regression_ground(facts: list[dict[str, Any]], rows: list[dict[str, Any]]) -> None:
    for kind in REGRESSION_KINDS:
        candidates = [item for item in facts if _kind(item) == kind]
        if not candidates:
            _check(rows, f"regression.{kind}.handle", True, skip=True, detail="no facts of this kind")
            continue
        resolved = None
        tried = 0
        for fact in candidates[:12]:
            handle = _handle(fact)
            drawing = _drawing(fact)
            if not handle:
                continue
            tried += 1
            result = _resolve(facts, handle=handle, drawing_id=drawing)
            hit = next(
                (
                    item for item in result.hits
                    if item.source == SOURCE_GROUND
                    and (item.preview or {}).get("fact_kind") == kind
                ),
                None,
            )
            if result.status == "ok" and hit is not None:
                resolved = (handle, drawing, hit)
                break
        _check(
            rows,
            f"regression.{kind}.handle",
            resolved is not None,
            detail=f"tried={tried} of {len(candidates)}",
            evidence={
                "handle": resolved[0] if resolved else None,
                "drawing_id": resolved[1] if resolved else None,
                "preview_keys": sorted((resolved[2].preview or {}).keys()) if resolved else [],
                "object_revision_ref": resolved[2].object_revision_ref if resolved else None,
            },
        )


def run_empty_preview_contract(rows: list[dict[str, Any]]) -> None:
    empty = {
        "record_id": "ground.axis-source:empty-preview@1",
        "stable_key": "ground.axis-source:empty-preview",
        "revision": 1,
        "fact_kind": "axis_source",
        "value": {"handle": "AAAA1", "drawing_id": "B03"},
    }
    result = resolve_selection(
        SelectionQuery(handle="AAAA1", drawing_id="B03"),
        facts=[empty],
    )
    hit = result.hits[0] if result.hits else None
    _check(
        rows,
        "edge.empty_preview_no_bbox",
        result.status == "ok" and hit is not None and hit.source == SOURCE_GROUND and not hit.object_revision_ref,
        detail="handle-only axis_source with no bbox/label must still ground-hit, not crash",
        evidence={
            "status": result.status,
            "preview": dict(hit.preview) if hit else {},
            "bbox": getattr(hit, "bbox", None),
        },
    )

    truncated = resolve_selection(
        SelectionQuery(bbox=(-1e9, -1e9, 1e9, 1e9), drawing_id="B03", limit=2),
        facts=[
            {
                "record_id": f"ground.axis-source:lim{index}@1",
                "stable_key": f"ground.axis-source:lim{index}",
                "revision": 1,
                "fact_kind": "axis_source",
                "value": {
                    "label": str(index),
                    "family": "numeric",
                    "handle": f"BBB{index:02X}",
                    "drawing_id": "B03",
                    "bbox": [float(index), 0.0, float(index), 10.0],
                },
            }
            for index in range(6)
        ],
    )
    _check(
        rows,
        "edge.limit_truncation",
        truncated.truncated and len(truncated.hits) == 2,
        detail=f"truncated={truncated.truncated} hits={len(truncated.hits)} limit={truncated.limit}",
    )


def run_unittests() -> dict[str, Any]:
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    for module in UNITTEST_MODULES:
        suite.addTests(loader.loadTestsFromName(module))
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    return {
        "run": result.testsRun,
        "failures": len(result.failures),
        "errors": len(result.errors),
        "skipped": len(result.skipped),
        "ok": result.wasSuccessful(),
    }


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    passed = [item for item in rows if item["status"] == "pass"]
    failed = [item for item in rows if item["status"] == "fail"]
    skipped = [item for item in rows if item["status"] == "skip"]
    return {
        "passed": [item["name"] for item in passed],
        "failed": [item["name"] for item in failed],
        "skipped": [item["name"] for item in skipped],
        "counts": {
            "pass": len(passed),
            "fail": len(failed),
            "skip": len(skipped),
        },
        "risk": "high" if failed else "low",
        "suggested_fix_order": [item["name"] for item in failed],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--project",
        type=Path,
        default=DEFAULT_PROJECT,
        help="Y-7-structure project root",
    )
    parser.add_argument("--json", type=Path, help="write full report JSON")
    parser.add_argument(
        "--unittest",
        action="store_true",
        help="also run selection/envelope/tool_invoke/ground_retrieval unit tests",
    )
    args = parser.parse_args()
    facts_path = args.project / "ground" / "facts.jsonl"
    if not facts_path.is_file():
        print(f"missing facts: {facts_path}", file=sys.stderr)
        return 2
    facts = _load_facts(facts_path)
    rows: list[dict[str, Any]] = []
    run_axis_function(facts, rows)
    run_red_lines(facts, rows)
    run_regression_ground(facts, rows)
    run_empty_preview_contract(rows)
    unittest_report = run_unittests() if args.unittest else None
    summary = summarize(rows)
    report = {
        "project": str(args.project),
        "facts": len(facts),
        "ground_point_tolerance": GROUND_POINT_TOLERANCE,
        "checks": rows,
        "summary": summary,
        "unittest": unittest_report,
        "not_tested": [
            "frontend hit-index pick payload (CH-4)",
            "frontend ground preview panel rendering (CH-4)",
            "live view.object.card on axis (must stay uncalled for ground hits)",
            "column grid-intersection adoption on the live project (unit-covered; re-run after CH-2)",
            "Door/Window/Opening live handle picks on Y-7-structure",
        ],
    }
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(text, encoding="utf-8")
    print(text)
    failed = summary["counts"]["fail"]
    if unittest_report is not None and not unittest_report["ok"]:
        return 1
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
