"""Read-only binding overlay over existing L4–L7 artifacts.

Does not mutate candidate_groups, does not touch pipeline/project.py, and
does not invent ZH1/ZH2 marks. Used to emit slot resolutions, task
readiness, and unique root-cause codes for compiled project directories.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from cdm_ir.bindings.canonicalization import merge_column_variants
from cdm_ir.bindings.diagnostics import readiness_report
from cdm_ir.bindings.models import ObjectBindingState, SlotResolution, SlotValue
from cdm_ir.bindings.propagation import propagate_type_invariants
from cdm_ir.bindings.slot_contracts import empty_slots


def drawing_names_from_outputs(outputs_root: str | Path) -> tuple[str, ...]:
    """Child dirs of ``outputs_root`` that already have a building-model."""

    root = Path(outputs_root).expanduser().resolve()
    if not root.is_dir():
        return ()
    names: list[str] = []
    for child in sorted(root.iterdir()):
        if not child.is_dir():
            continue
        if (child / "building-model" / "building_objects.jsonl").is_file():
            names.append(child.name)
    return tuple(names)


def diagnose_project(project_dir: str | Path) -> dict[str, Any]:
    """Diagnose one compiled project directory without rewriting it."""

    root = Path(project_dir).expanduser().resolve()
    objects = _read_jsonl(root / "building-model" / "building_objects.jsonl")
    candidates = _read_jsonl(root / "spatial-observations" / "candidate_groups.jsonl")
    bindings = _read_jsonl(root / "building-model" / "object_bindings.jsonl")
    geometries = _read_jsonl(root / "geometry" / "parametric_geometries.jsonl")
    model_summary = _read_json(root / "building-model" / "summary.json")
    geometry_summary = _read_json(root / "geometry" / "summary.json")

    by_type = _group(objects, "object_type")
    geom_by_id = {
        str(item.get("object_id") or item.get("source_object_ref") or ""): item
        for item in geometries
        if item.get("object_id") or item.get("source_object_ref")
    }
    catalog = _catalog_pile_types(by_type.get("PileType", ()))

    pile_rows = [
        _diagnose_pile(item, catalog, geom_by_id.get(_object_id(item), {}))
        for item in by_type.get("PileInstance", ())
    ]
    beam_rows = [
        _diagnose_beam(item, geom_by_id.get(_object_id(item), {}))
        for item in by_type.get("BeamInstance", ())
    ]
    column_rows = _diagnose_columns(
        types=by_type.get("ColumnType", ()),
        segments=by_type.get("ColumnDesignSegment", ()),
        candidates=_kind(candidates, "column"),
        bindings=bindings,
    )
    cap_rows = [
        _diagnose_pile_cap(item, geom_by_id.get(_object_id(item), {}))
        for item in by_type.get("PileCapInstance", ())
    ]

    rows = pile_rows + beam_rows + column_rows["instances"] + cap_rows
    return {
        "schema_version": "0.1.0",
        "object_type": "BindingRootCauseReport",
        "project_dir": str(root),
        "inputs": {
            "candidate_groups": len(candidates),
            "building_objects": len(objects),
            "object_bindings": len(bindings),
            "parametric_geometries": len(geometries),
        },
        "legacy_summaries": {
            "building_model": model_summary,
            "geometry": geometry_summary,
        },
        "objects": rows,
        "columns": column_rows["summary"],
        "counts": {
            "objects": len(rows),
            "by_element_class": dict(Counter(item["element_class"] for item in rows)),
            "by_root_cause": dict(Counter(item["root_cause"] or "parameterizable" for item in rows)),
            "preview_3d_ready": sum(1 for item in rows if item["readiness"]["preview_3d"]["ready"]),
            "concrete_qto_ready": sum(1 for item in rows if item["readiness"]["concrete_qto"]["ready"]),
            "rebar_qto_ready": sum(1 for item in rows if item["readiness"]["rebar_qto"]["ready"]),
            "unmarked_piles_without_assigned_mark": sum(
                1
                for item in pile_rows
                if item["slots"]["identity.pile_mark"]["value"] is None
            ),
            "piles_with_invariant_length": sum(
                1
                for item in pile_rows
                if item["slots"]["vertical.length"]["status"] == "resolved_invariant"
            ),
        },
    }


def diagnose_drawings(
    outputs_root: str | Path,
    names: Sequence[str],
) -> dict[str, Any]:
    if not names:
        raise ValueError("drawing names are required (pass names or derive from the project)")
    root = Path(outputs_root).expanduser().resolve()
    drawings: list[dict[str, Any]] = []
    for name in names:
        project = root / name
        if not (project / "building-model" / "building_objects.jsonl").is_file():
            drawings.append({"drawing": name, "status": "missing", "project_dir": str(project)})
            continue
        report = diagnose_project(project)
        report["drawing"] = name
        report["status"] = "ok"
        drawings.append(report)
    return {
        "schema_version": "0.1.0",
        "object_type": "DrawingBindingRootCauseReport",
        "drawings": drawings,
        "totals": {
            "objects": sum(item.get("counts", {}).get("objects", 0) for item in drawings),
            "preview_3d_ready": sum(
                item.get("counts", {}).get("preview_3d_ready", 0) for item in drawings
            ),
            "by_root_cause": _merge_counts(
                item.get("counts", {}).get("by_root_cause", {}) for item in drawings
            ),
        },
    }


def write_report(report: Mapping[str, Any], destination: str | Path) -> Path:
    path = Path(destination).expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _diagnose_pile(
    instance: Mapping[str, Any],
    catalog: Sequence[Mapping[str, Any]],
    geometry: Mapping[str, Any],
) -> dict[str, Any]:
    adopted = instance.get("pile_mark")
    record = propagate_type_invariants(
        instance_id=_object_id(instance),
        type_candidates=catalog,
        adopted_mark=adopted,
    )
    slots = empty_slots("pile")
    for name, payload in record["slots"].items():
        slots[name] = _slot_from_record(payload)
    center = _adopted_value(instance, "plan_center")
    if center is not None:
        slots["location.plan_center"] = SlotResolution(
            slot="location.plan_center",
            status="resolved_direct",
            value=center,
            evidence_refs=tuple(
                (instance.get("property_states") or {})
                .get("plan_center", {})
                .get("evidence_refs")
                or ()
            ),
        )
    profile = _adopted_value(instance, "profile")
    if slots["profile.section"].value is None and profile is not None:
        slots["profile.section"] = SlotResolution(
            slot="profile.section",
            status="resolved_direct",
            value=profile,
        )
    return _object_row(
        instance,
        element_class="pile",
        slots=slots,
        extra={
            "type_status": record["type_status"],
            "type_candidates": record["type_candidates"],
            "legacy_geometry_status": geometry.get("status"),
            "legacy_vertical_basis": geometry.get("vertical_basis"),
            "assigned_pile_mark": slots["identity.pile_mark"].value,
        },
    )


def _diagnose_beam(instance: Mapping[str, Any], geometry: Mapping[str, Any]) -> dict[str, Any]:
    slots = empty_slots("beam")
    mark = instance.get("member_mark")
    if mark:
        slots["identity.member_mark"] = SlotResolution(
            slot="identity.member_mark",
            status="resolved_direct",
            value=mark,
            evidence_refs=tuple(instance.get("evidence_refs") or ()),
        )
    else:
        slots["identity.member_mark"] = SlotResolution(
            slot="identity.member_mark",
            status="missing",
            reason_code="UNLABELED_MEMBER_NO_PROFILE",
        )
    axis = instance.get("axis")
    if isinstance(axis, Mapping) and (axis.get("start") or axis.get("length") is not None):
        slots["geometry.axis"] = SlotResolution(
            slot="geometry.axis",
            status="resolved_direct",
            value=axis,
        )
        if axis.get("length") is not None:
            slots["geometry.axis_length"] = SlotResolution(
                slot="geometry.axis_length",
                status="resolved_direct",
                value=axis.get("length"),
            )
    profile = _adopted_value(instance, "profile")
    if profile is None and isinstance(instance.get("completeness"), Mapping):
        profile = None
    if isinstance(profile, Mapping):
        slots["profile.width"] = SlotResolution(
            slot="profile.width",
            status="resolved_direct",
            value=profile.get("width"),
        )
        slots["profile.height"] = SlotResolution(
            slot="profile.height",
            status="resolved_direct",
            value=profile.get("height") or profile.get("depth"),
        )
    elif not mark:
        slots["profile.width"] = SlotResolution(
            slot="profile.width",
            status="missing",
            reason_code="UNLABELED_MEMBER_NO_PROFILE",
        )
        slots["profile.height"] = SlotResolution(
            slot="profile.height",
            status="missing",
            reason_code="UNLABELED_MEMBER_NO_PROFILE",
        )
    return _object_row(
        instance,
        element_class="beam",
        slots=slots,
        extra={
            "legacy_geometry_status": geometry.get("status")
            or instance.get("completeness_status"),
            "sheet_ref": instance.get("sheet_ref"),
        },
    )


def _diagnose_columns(
    *,
    types: Sequence[Mapping[str, Any]],
    segments: Sequence[Mapping[str, Any]],
    candidates: Sequence[Mapping[str, Any]],
    bindings: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    column_bindings = [
        item
        for item in bindings
        if item.get("object_type") == "BuildingObjectBinding"
        and item.get("column_design_segment_ref")
    ]
    by_segment: dict[str, list[str]] = defaultdict(list)
    for item in column_bindings:
        by_segment[str(item["column_design_segment_ref"])].append(
            str(item.get("candidate_group_ref") or "")
        )
    extra = sum(max(0, len(refs) - 1) for refs in by_segment.values())

    merge_items = []
    for item in types:
        scopes = item.get("applicable_level_scopes") or []
        scope = scopes[0] if scopes else {}
        marks = item.get("member_marks") or []
        merge_items.append(
            {
                "building_ref": item.get("building_ref"),
                "member_mark": marks[0] if marks else None,
                "level_scope": scope,
                "profile": item.get("profile"),
                "material": item.get("material"),
                "reinforcement": item.get("reinforcement"),
                "sheet_ref": item.get("sheet_ref"),
                "observation_ref": (item.get("observation_refs") or [None])[0],
                "column_type_id": item.get("column_type_id") or item.get("object_id"),
            }
        )
    merged = merge_column_variants(merge_items)
    variants = [item for item in merged if item.get("kind") == "ColumnTypeVariant"]

    rows: list[dict[str, Any]] = []
    for segment in segments:
        slots = empty_slots("column")
        marks = segment.get("member_marks") or (
            [segment.get("member_mark")] if segment.get("member_mark") else []
        )
        if marks:
            slots["identity.member_mark"] = SlotResolution(
                slot="identity.member_mark",
                status="resolved_direct",
                value=marks[0],
            )
        profile = segment.get("profile")
        if isinstance(profile, Mapping):
            slots["profile.width"] = SlotResolution(
                slot="profile.width",
                status="resolved_direct",
                value=profile.get("width"),
            )
            slots["profile.depth"] = SlotResolution(
                slot="profile.depth",
                status="resolved_direct",
                value=profile.get("depth"),
            )
        reject = None
        segment_id = str(segment.get("column_design_segment_id") or _object_id(segment))
        if len(by_segment.get(segment_id, ())) > 1:
            reject = None  # keep the surviving segment; extras are counted below
        rows.append(
            _object_row(
                segment,
                element_class="column",
                slots=slots,
                extra={"legacy_status": segment.get("completeness_status")},
                reject_reason=reject,
            )
        )

    duplicate_rows = []
    for segment_ref, refs in by_segment.items():
        if len(refs) <= 1:
            continue
        for candidate_ref in refs[1:]:
            slots = empty_slots("column")
            duplicate_rows.append(
                _object_row(
                    {
                        "object_id": candidate_ref,
                        "object_type": "CandidateGroup",
                        "evidence_refs": [],
                    },
                    element_class="column",
                    slots=slots,
                    extra={
                        "surviving_segment_ref": segment_ref,
                        "duplicate_of": refs[0],
                    },
                    reject_reason="DUPLICATE_REPRESENTATION",
                    lifecycle="detected_candidate",
                )
            )
    return {
        "instances": rows + duplicate_rows,
        "summary": {
            "column_candidates": len(candidates),
            "column_design_segments": len(segments),
            "column_types": len(types),
            "canonical_variants": len(variants),
            "canonical_conflicts": sum(1 for item in variants if item.get("status") == "conflict"),
            "duplicate_representations": extra,
            "unexplained_drop": max(0, len(candidates) - len(segments) - extra),
            "family_merge": merged,
        },
    }


def _diagnose_pile_cap(instance: Mapping[str, Any], geometry: Mapping[str, Any]) -> dict[str, Any]:
    slots = empty_slots("pile_cap")
    mark = instance.get("pile_cap_mark") or instance.get("member_mark")
    if mark:
        slots["identity.pile_cap_mark"] = SlotResolution(
            slot="identity.pile_cap_mark",
            status="resolved_direct",
            value=mark,
        )
    else:
        slots["identity.pile_cap_mark"] = SlotResolution(
            slot="identity.pile_cap_mark",
            status="missing",
            reason_code="NO_OBJECT_IDENTITY",
        )
    return _object_row(
        instance,
        element_class="pile_cap",
        slots=slots,
        extra={"legacy_geometry_status": geometry.get("status")},
    )


def _catalog_pile_types(types: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in types:
        marks = [str(mark) for mark in item.get("pile_marks") or () if mark]
        if not marks:
            continue
        for mark in marks:
            rows.append(
                {
                    "type_ref": item.get("pile_type_id") or item.get("object_id"),
                    "pile_mark": mark,
                    "profile": item.get("profile") or item.get("type_designation"),
                    "pile_length_m": item.get("pile_length_m"),
                    "head_elevation_m": item.get("top_elevation_m"),
                    "toe_elevation_m": None,
                    "material": (item.get("material") or {}).get("strength_grade")
                    if isinstance(item.get("material"), Mapping)
                    else item.get("material"),
                    "evidence_refs": list(item.get("evidence_refs") or []),
                }
            )
    return rows


def _object_row(
    instance: Mapping[str, Any],
    *,
    element_class: str,
    slots: Mapping[str, SlotResolution],
    extra: Mapping[str, Any] | None = None,
    reject_reason: str | None = None,
    lifecycle: str = "identified_instance",
) -> dict[str, Any]:
    state = ObjectBindingState(
        object_ref=_object_id(instance),
        element_class=element_class,
        lifecycle=lifecycle,
        slots=slots,
        reject_reason=reject_reason,
    )
    report = readiness_report(state)
    row = {
        "object_ref": state.object_ref,
        "element_class": element_class,
        "lifecycle": lifecycle,
        "slots": {name: slot.to_record() for name, slot in slots.items()},
        "root_cause": report["root_cause"],
        "readiness": report["readiness"],
        "parameterizable": report["parameterizable"],
        "evidence_refs": list(instance.get("evidence_refs") or []),
    }
    if extra:
        row.update(extra)
    return row


def _slot_from_record(payload: Mapping[str, Any]) -> SlotResolution:
    alternatives = tuple(
        SlotValue(
            value=item.get("value"),
            type_ref=item.get("type_ref"),
            evidence_refs=tuple(item.get("evidence_refs") or ()),
            derivation=item.get("derivation"),
        )
        for item in payload.get("alternatives") or ()
        if isinstance(item, Mapping)
    )
    return SlotResolution(
        slot=str(payload.get("slot") or ""),
        status=str(payload.get("status") or "missing"),
        value=payload.get("value"),
        alternatives=alternatives,
        evidence_refs=tuple(payload.get("evidence_refs") or ()),
        reason_code=payload.get("reason_code"),
        derivation=payload.get("derivation"),
    )


def _adopted_value(instance: Mapping[str, Any], predicate: str) -> Any:
    if instance.get(predicate) not in (None, "", [], {}):
        return instance.get(predicate)
    state = (instance.get("property_states") or {}).get(predicate) or {}
    alternatives = state.get("alternatives") or []
    if str(state.get("status") or "").startswith("adopted") and alternatives:
        return alternatives[0]
    return None


def _object_id(item: Mapping[str, Any]) -> str:
    for key in (
        "object_id",
        "pile_instance_id",
        "beam_instance_id",
        "column_design_segment_id",
        "pile_cap_instance_id",
        "candidate_group_id",
    ):
        if item.get(key):
            return str(item[key])
    return ""


def _kind(items: Sequence[Mapping[str, Any]], kind: str) -> list[Mapping[str, Any]]:
    return [
        item
        for item in items
        if str(item.get("candidate_kind") or item.get("kind") or "").lower() == kind
    ]


def _group(items: Sequence[Mapping[str, Any]], key: str) -> dict[str, list[Mapping[str, Any]]]:
    grouped: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for item in items:
        grouped[str(item.get(key) or "")].append(item)
    return grouped


def _merge_counts(groups: Iterable[Mapping[str, int]]) -> dict[str, int]:
    total: Counter[str] = Counter()
    for group in groups:
        total.update(group)
    return dict(total)


from cdm_ir.core.io import read_jsonl as _read_jsonl  # noqa: E402（IO 收敛到 core）


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}
    return payload if isinstance(payload, dict) else {}


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Read-only binding diagnosis for compiled projects")
    parser.add_argument(
        "--outputs",
        default=str(Path(__file__).resolve().parents[2] / "outputs"),
    )
    parser.add_argument(
        "--names",
        nargs="+",
        help="Project directory names under --outputs. Default: dirs that have building-model.",
    )
    parser.add_argument(
        "--destination",
        default=str(
            Path(__file__).resolve().parents[2]
            / "outputs"
            / "bindings-diagnostics"
            / "drawings_root_cause.json"
        ),
    )
    args = parser.parse_args(argv)
    names = tuple(args.names) if args.names else drawing_names_from_outputs(args.outputs)
    if not names:
        parser.error("no drawing names: pass --names or compile projects under --outputs")
    report = diagnose_drawings(args.outputs, names)
    path = write_report(report, args.destination)
    print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
