"""Evidence-preserving projection from slab candidates to slab objects.

The L3 slab extractor answers the geometric identity question.  This module
turns that answer into a stable object-facing contract without re-reading CAD
or guessing missing parameters.  A value is published only when its source
candidate carries evidence; everything else is recorded in ``unresolved``.
"""

from __future__ import annotations

import copy
import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from cdm_ir.disciplines.structure.extractors.contracts import (
    make_candidate,
    make_coverage,
    make_scope,
    make_source,
    make_subject,
)
from cdm_ir.evidence.compat import (
    consumed_presenter_fingerprint,
    sha256_file,
    stamp_page_contract,
    write_artifact_manifest,
)

SCHEMA_ID = "cdm.structure_slab_projection/1.0.0"
PAGE_SCHEMA_ID = "cdm.structure_slab_projection_page/1.0.0"
SCHEMA_VERSION = "1.0.0"


def project_slab_candidate(candidate: Mapping[str, Any]) -> dict[str, Any]:
    """Return one traceable slab projection while preserving candidate fields.

    Keeping the original candidate fields makes the projection backwards
    compatible with existing overlays.  The direct ``mark``/``outline``/
    ``axis_bay`` fields are the formal slab-object interface.
    """

    if str(candidate.get("candidate_kind") or "") != "slab":
        raise ValueError("slab projection only accepts candidate_kind=slab")

    result = copy.deepcopy(dict(candidate))
    mark = _project_mark(candidate)
    outline = _project_outline(candidate)
    axes = _project_axis_bay(candidate)
    thickness = _project_thickness(candidate)
    elevation = _project_elevation(candidate)
    scope = _project_scope(candidate)

    unresolved: list[dict[str, Any]] = []
    for field, value in (
        ("mark", mark),
        ("outline", outline),
        ("axis_bay", axes),
        ("thickness", thickness),
        ("top_elevation", elevation),
        ("level_scope", scope),
    ):
        status = str(value.get("status") or "unresolved")
        if status not in {"resolved", "evidenced"}:
            unresolved.append(
                {
                    "field": field,
                    "status": status,
                    "reason": str(value.get("unresolved_reason") or status),
                    "evidence_refs": list(value.get("evidence_refs") or ()),
                }
            )

    grouped_refs = {
        "mark": list(mark.get("evidence_refs") or ()),
        "outline": list(outline.get("evidence_refs") or ()),
        "axis_bay": list(axes.get("evidence_refs") or ()),
        "thickness": list(thickness.get("evidence_refs") or ()),
        "elevation": list(elevation.get("evidence_refs") or ()),
        "scope": list(scope.get("evidence_refs") or ()),
        "candidate": _refs(candidate.get("evidence_refs") or ()),
    }
    all_refs = _refs(ref for values in grouped_refs.values() for ref in values)
    candidate_ref = str(candidate.get("candidate_group_id") or "")
    object_ref = str(
        (candidate.get("vertical_parameters_candidate") or {}).get("object_ref")
        if isinstance(candidate.get("vertical_parameters_candidate"), Mapping)
        else ""
    )
    if not object_ref:
        object_ref = candidate_ref.replace("candidate-group:", "slab-projection:", 1)

    result.update(
        {
            "schema_id": SCHEMA_ID,
            "schema_version": SCHEMA_VERSION,
            "object_type": "SlabProjection",
            "projection_kind": "evidence_anchored_slab_object",
            "slab_object_ref": object_ref,
            "source_candidate_ref": candidate_ref or None,
            "drawing_number": _drawing_of(candidate),
            "mark": mark,
            "outline": outline,
            "axis_bay": axes,
            "thickness": thickness,
            "elevation": elevation,
            "scope": scope,
            "source_refs": grouped_refs,
            "unresolved": unresolved,
            "projection_status": "resolved" if not unresolved else "partially_resolved",
        }
    )
    if all_refs:
        result["evidence_refs"] = all_refs
        result.setdefault(
            "source_record_id",
            next((ref for ref in all_refs if ref.startswith("source-record:")), ""),
        )
        result.setdefault(
            "occurrence_id",
            next((ref for ref in all_refs if ref.startswith("occurrence:")), ""),
        )
    result["review_candidates"] = _review_candidates(result)
    return result


def project_slab_candidates(
    candidates: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Group formal slab projections by drawing for component output."""

    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for candidate in candidates:
        if str(candidate.get("candidate_kind") or "") != "slab":
            continue
        projected = project_slab_candidate(candidate)
        drawing = str(projected.get("drawing_number") or "UNKNOWN")
        grouped[drawing].append(projected)

    rows: list[dict[str, Any]] = []
    for drawing in sorted(grouped):
        slabs = sorted(
            grouped[drawing],
            key=lambda item: (
                tuple(item.get("bbox") or ()),
                str((item.get("mark") or {}).get("value") or ""),
                str(item.get("source_candidate_ref") or ""),
            ),
        )
        unresolved_fields = sum(len(item.get("unresolved") or ()) for item in slabs)
        unresolved_slabs = sum(
            item.get("projection_status") != "resolved" for item in slabs
        )
        page_refs = _refs(
            ref for item in slabs for ref in item.get("evidence_refs") or ()
        )
        row = {
            "schema_id": PAGE_SCHEMA_ID,
            "schema_version": SCHEMA_VERSION,
            "object_type": "SlabProjectionPage",
            "drawing_number": drawing,
            "slabs": slabs,
            # Compatibility for component consumers that still read candidates.
            "candidates": slabs,
            "counts": {
                "slabs": len(slabs),
                "resolved": sum(
                    item.get("projection_status") == "resolved" for item in slabs
                ),
                "partially_resolved": sum(
                    item.get("projection_status") == "partially_resolved"
                    for item in slabs
                ),
                "unresolved_fields": unresolved_fields,
            },
            "coverage": make_coverage(
                "slab_extractor",
                # A projection proves the state of emitted candidates only.  It
                # cannot prove that every slab on the drawing was discovered.
                status="partial",
                drawing_id=drawing,
                object_classes=["structural_slab"],
                parameter_families=[
                    "identity",
                    "outline",
                    "axis_bay",
                    "thickness",
                    "elevation",
                    "level_scope",
                ],
                candidate_count=len(slabs),
                unresolved_count=unresolved_slabs,
                evidence_refs=page_refs,
                notes=[
                    "candidate projection coverage only",
                    "full drawing slab recall is not established",
                    "missing values are retained in slab.unresolved",
                ],
            ),
            "evidence_refs": page_refs,
        }
        revision = _revision_of(slabs[0]) if slabs else "unknown"
        rows.append(
            stamp_page_contract(
                row,
                drawing_number=drawing,
                revision_key=revision,
                members=slabs,
                schema_id=PAGE_SCHEMA_ID,
            )
        )
    return rows


def run_project_slab_projection(
    destination: str | Path,
    candidates: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Write ``components/slab_extractor`` from the current candidate truth."""

    root = Path(destination).expanduser().resolve()
    groups_path = root / "spatial-observations" / "candidate_groups.jsonl"
    source = list(candidates) if candidates is not None else _read_jsonl(groups_path)
    rows = project_slab_candidates(source)
    folder = root / "components" / "slab_extractor"
    folder.mkdir(parents=True, exist_ok=True)
    output = folder / "observations.jsonl"
    _write_jsonl(output, rows)

    total = sum(int((row.get("counts") or {}).get("slabs") or 0) for row in rows)
    unresolved_fields = sum(
        int((row.get("counts") or {}).get("unresolved_fields") or 0) for row in rows
    )
    consumed = consumed_presenter_fingerprint(root)
    write_artifact_manifest(
        folder / "manifest.json",
        extractor_id="slab_extractor",
        schema_ids=[SCHEMA_ID, PAGE_SCHEMA_ID, "cdm.identity_candidate/1.0.0"],
        artifact_path=output,
        consumed=consumed,
        extra={
            "id": "slab_extractor",
            "status": "projected",
            "record_count": total,
            "drawing_count": len(rows),
            "unresolved_field_count": unresolved_fields,
        },
        role="projection",
        projects_from=str(groups_path),
        source_content_hash=sha256_file(groups_path) if groups_path.is_file() else "",
    )
    return {
        "id": "slab_extractor",
        "status": "projected",
        "record_count": total,
        "drawing_count": len(rows),
        "unresolved_field_count": unresolved_fields,
        "source": str(output),
    }


def _project_mark(candidate: Mapping[str, Any]) -> dict[str, Any]:
    marks = [
        item
        for item in candidate.get("member_mark_candidates") or ()
        if isinstance(item, Mapping)
        and str(item.get("role") or "") == "slab_mark"
        and str(item.get("value") or "").strip()
    ]
    values = list(dict.fromkeys(str(item["value"]).strip() for item in marks))
    refs = _refs(ref for item in marks for ref in item.get("evidence_refs") or ())
    if len(values) == 1 and refs:
        return {
            "status": "evidenced",
            "value": values[0],
            "basis": list(dict.fromkeys(str(item.get("basis") or "") for item in marks)),
            "evidence_refs": refs,
        }
    return {
        "status": "conflicting" if len(values) > 1 else "unresolved",
        "value": None,
        "candidates": values,
        "evidence_refs": refs,
        "unresolved_reason": (
            "multiple_slab_marks" if len(values) > 1 else "missing_evidenced_slab_mark"
        ),
    }


def _project_outline(candidate: Mapping[str, Any]) -> dict[str, Any]:
    boundary = candidate.get("boundary_candidate")
    boundary = dict(boundary) if isinstance(boundary, Mapping) else {}
    # ``candidate.bbox`` and ``profile_candidate`` can describe other geometry.
    # Only the closed-boundary record may prove a slab outline.
    bbox = boundary.get("bbox")
    valid_bbox = (
        isinstance(bbox, Sequence)
        and not isinstance(bbox, (str, bytes))
        and len(bbox) == 4
        and all(isinstance(value, (int, float)) for value in bbox)
    )
    refs = _refs(boundary.get("evidence_refs") or ())
    handles = list(
        dict.fromkeys(
            str(value) for value in candidate.get("outline_handles") or () if value
        )
    )
    if valid_bbox and refs:
        return {
            "status": "evidenced",
            "shape": str(boundary.get("shape") or "rectangle"),
            "bbox": list(bbox),
            "unit": boundary.get("unit") or candidate.get("length_unit"),
            "edge_coverage": dict(boundary.get("edge_coverage") or {}),
            "handles": handles,
            "basis": boundary.get("basis"),
            "evidence_refs": refs,
        }
    return {
        "status": "unresolved",
        "shape": None,
        "bbox": None,
        "handles": handles,
        "evidence_refs": refs,
        "unresolved_reason": "missing_evidenced_closed_outline",
    }


def _project_axis_bay(candidate: Mapping[str, Any]) -> dict[str, Any]:
    grid = candidate.get("grid_location_candidate")
    grid = dict(grid) if isinstance(grid, Mapping) else {}
    bay = grid.get("axis_bay")
    if not isinstance(bay, Mapping):
        basis = candidate.get("recognition_basis")
        bay = (basis or {}).get("axis_bay") if isinstance(basis, Mapping) else None
    bay = dict(bay) if isinstance(bay, Mapping) else {}
    numeric = _axis_pair(bay.get("numeric"))
    letter = _axis_pair(bay.get("letter"))
    # Nearest-intersection ``axis_refs`` do not necessarily identify all four
    # bay boundaries.  Require field-scoped provenance for the bay itself.
    refs = _refs(
        (
            *_field_refs(grid, "axis_bay"),
            *_field_refs(bay, "axis_bay"),
            *(bay.get("evidence_refs") or ()),
        )
    )
    complete = all((numeric.get("from"), numeric.get("to"), letter.get("from"), letter.get("to")))
    any_value = any((numeric.get("from"), numeric.get("to"), letter.get("from"), letter.get("to")))
    if complete and refs:
        status = "evidenced"
        reason = None
    elif any_value and refs:
        status = "partial"
        reason = "incomplete_axis_bay"
    else:
        status = "unresolved"
        reason = (
            "missing_direct_axis_bay_evidence"
            if any_value
            else "missing_axis_bay"
        )
    return {
        "status": status,
        "numeric": numeric,
        "letter": letter,
        "grid_system_ref": grid.get("grid_system_ref"),
        "intersection_ref": grid.get("intersection_ref"),
        "evidence_refs": refs,
        "unresolved_reason": reason,
    }


def _project_thickness(candidate: Mapping[str, Any]) -> dict[str, Any]:
    sources: list[tuple[float, str, list[str], str | None]] = []
    for field, value_key in (
        ("thickness_candidate", "value_mm"),
        ("vertical_parameters_candidate", "thickness_mm"),
    ):
        item = candidate.get(field)
        if not isinstance(item, Mapping) or not isinstance(item.get(value_key), (int, float)):
            continue
        # A thickness_candidate is already field-specific.  A multi-field
        # vertical record must provide thickness-scoped refs explicitly.
        refs = (
            _refs(item.get("evidence_refs") or ())
            if field == "thickness_candidate"
            else _field_refs(item, "thickness")
        )
        if refs:
            sources.append(
                (float(item[value_key]), field, refs, str(item.get("basis") or "") or None)
            )
    values = sorted({value for value, _field, _refs_, _basis in sources})
    refs = _refs(ref for _value, _field, refs_, _basis in sources for ref in refs_)
    if len(values) == 1:
        return {
            "status": "evidenced",
            "value_mm": values[0],
            "basis": list(dict.fromkeys(basis for *_head, basis in sources if basis)),
            "source_text": next(
                (
                    str(item.get("source_text") or "")
                    for item in (candidate.get("thickness_candidate"),)
                    if isinstance(item, Mapping) and str(item.get("source_text") or "")
                ),
                None,
            ),
            "evidence_refs": refs,
        }
    return {
        "status": "conflicting" if len(values) > 1 else "unresolved",
        "value_mm": None,
        "candidates_mm": values,
        "evidence_refs": refs,
        "unresolved_reason": (
            "conflicting_evidenced_thickness" if len(values) > 1 else "missing_evidenced_thickness"
        ),
    }


def _project_elevation(candidate: Mapping[str, Any]) -> dict[str, Any]:
    vertical = candidate.get("vertical_parameters_candidate")
    vertical = dict(vertical) if isinstance(vertical, Mapping) else {}
    top = vertical.get("top_elevation_m")
    bottom = vertical.get("bottom_elevation_m")
    top_refs = _field_refs(vertical, "top_elevation")
    bottom_refs = _field_refs(vertical, "bottom_elevation")
    common_vertical_refs = _refs(vertical.get("evidence_refs") or ())
    vertical_text = str(vertical.get("source_text") or "")
    if isinstance(top, (int, float)) and not top_refs and _text_supports_elevation(
        vertical_text, float(top)
    ):
        top_refs = common_vertical_refs
    if isinstance(bottom, (int, float)) and not bottom_refs and _text_supports_elevation(
        vertical_text, float(bottom)
    ):
        bottom_refs = common_vertical_refs

    level = candidate.get("level_scope")
    level = dict(level) if isinstance(level, Mapping) else {}
    level_text = str(level.get("source_expression") or "")
    if isinstance(top, (int, float)) and not top_refs and _text_supports_elevation(
        level_text, float(top)
    ):
        top_refs = _refs(level.get("evidence_refs") or ())

    refs = _refs([*top_refs, *bottom_refs])
    if isinstance(top, (int, float)) and top_refs:
        return {
            "status": "evidenced",
            "top_m": float(top),
            "bottom_m": (
                float(bottom)
                if isinstance(bottom, (int, float)) and bottom_refs
                else None
            ),
            "datum": vertical.get("datum"),
            "basis": vertical.get("basis"),
            "top_evidence_refs": top_refs,
            "bottom_evidence_refs": bottom_refs,
            "evidence_refs": refs,
        }
    return {
        "status": "unresolved",
        "top_m": None,
        "bottom_m": None,
        "datum": None,
        "top_evidence_refs": top_refs,
        "bottom_evidence_refs": bottom_refs,
        "evidence_refs": refs,
        "unresolved_reason": "missing_evidenced_top_elevation",
    }


def _field_refs(item: Mapping[str, Any], field: str) -> list[str]:
    """Return provenance explicitly scoped to one projected field."""

    values: list[Any] = []
    for key in (f"{field}_evidence_refs", f"{field}_source_refs"):
        values.extend(item.get(key) or ())
    for key in ("evidence_by_field", "source_refs_by_field"):
        mapping = item.get(key)
        if isinstance(mapping, Mapping):
            values.extend(mapping.get(field) or ())
    return _refs(values)


_ELEVATION_TOKEN_RE = re.compile(
    r"(?:标高|高程|板顶(?:面)?(?:结构)?标高)\s*[:：=]?\s*([±+\-]?\d+(?:\.\d+)?)\s*(?:m|米)?",
    re.IGNORECASE,
)


def _text_supports_elevation(text: str, expected_m: float) -> bool:
    """True only when raw sourced text explicitly states the same elevation."""

    for token in _ELEVATION_TOKEN_RE.findall(str(text or "")):
        normalized = token.replace("±", "")
        try:
            if abs(float(normalized) - expected_m) <= 1e-6:
                return True
        except ValueError:
            continue
    return False


def _review_candidates(projection: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Publish common review contracts from values already proven above."""

    mark = projection.get("mark") or {}
    outline = projection.get("outline") or {}
    axes = projection.get("axis_bay") or {}
    thickness = projection.get("thickness") or {}
    elevation = projection.get("elevation") or {}
    scope_record = projection.get("scope") or {}
    mark_value = str(mark.get("value") or "").strip()
    if not mark_value:
        return []

    source_refs = _refs(projection.get("evidence_refs") or ())
    bbox = outline.get("bbox") if isinstance(outline.get("bbox"), Sequence) else None
    source = make_source(
        drawing_id=str(projection.get("sheet_ref") or "") or None,
        drawing_number=str(projection.get("drawing_number") or "") or None,
        source_refs=source_refs,
        bbox=bbox,
        locator={
            "view_ref": projection.get("view_ref"),
            "candidate_ref": projection.get("source_candidate_ref"),
        },
    )
    level = scope_record.get("level") or {}
    level_name = None
    if isinstance(level, Mapping):
        level_name = level.get("source_expression") or level.get("level_ref")
    axis_refs = _refs(axes.get("evidence_refs") or ())
    common_scope = make_scope(
        level=str(level_name or "") or None,
        elevation=(
            {"top_m": elevation.get("top_m"), "bottom_m": elevation.get("bottom_m")}
            if elevation.get("status") == "evidenced"
            else None
        ),
        axis_refs=axis_refs,
    )
    subject = make_subject(
        "structural_slab",
        object_id=str(projection.get("slab_object_ref") or "") or None,
        object_mark=mark_value,
    )
    unresolved = [str(item.get("field") or "") for item in projection.get("unresolved") or ()]
    records = [
        make_candidate(
            "slab_extractor",
            record_kind="object",
            subject=subject,
            property_name="identity",
            value={
                "mark": mark_value,
                "outline": {
                    "shape": outline.get("shape"),
                    "bbox": outline.get("bbox"),
                    "unit": outline.get("unit"),
                },
                "axis_bay": {
                    "numeric": axes.get("numeric"),
                    "letter": axes.get("letter"),
                },
            },
            raw_text=mark_value,
            source=source,
            scope=common_scope,
            operator="exists",
            confidence=float((projection.get("confidence") or {}).get("geometry") or 1.0),
            unresolved=unresolved,
        )
    ]
    thickness_text = str(thickness.get("source_text") or "").strip()
    if thickness.get("status") == "evidenced" and thickness_text:
        records.append(
            make_candidate(
                "slab_extractor",
                record_kind="property",
                subject=subject,
                property_name="thickness",
                value=thickness.get("value_mm"),
                raw_text=thickness_text,
                source=make_source(
                    drawing_id=str(projection.get("sheet_ref") or "") or None,
                    drawing_number=str(projection.get("drawing_number") or "") or None,
                    source_refs=thickness.get("evidence_refs") or (),
                ),
                scope=common_scope,
                unit="mm",
                confidence=1.0,
            )
        )
    return records


def _project_scope(candidate: Mapping[str, Any]) -> dict[str, Any]:
    level = candidate.get("level_scope")
    level = copy.deepcopy(dict(level)) if isinstance(level, Mapping) else {}
    refs = _refs(level.get("evidence_refs") or ())
    resolved = str(level.get("status") or "") == "resolved" and bool(refs)
    return {
        "status": "evidenced" if resolved else "unresolved",
        "drawing_number": _drawing_of(candidate),
        "sheet_ref": candidate.get("sheet_ref"),
        "view_ref": candidate.get("view_ref"),
        "level": level or None,
        "evidence_refs": refs,
        "unresolved_reason": None if resolved else "missing_evidenced_level_scope",
    }


def _axis_pair(value: Any) -> dict[str, Any]:
    pair = dict(value) if isinstance(value, Mapping) else {}
    return {
        "from": str(pair["from"]) if pair.get("from") not in {None, ""} else None,
        "to": str(pair["to"]) if pair.get("to") not in {None, ""} else None,
        "labels": [str(item) for item in pair.get("labels") or () if item not in {None, ""}],
    }


def _drawing_of(candidate: Mapping[str, Any]) -> str:
    explicit = str(candidate.get("drawing_number") or "").strip()
    if explicit:
        return explicit.upper()
    candidate_id = str(candidate.get("candidate_group_id") or "")
    parts = candidate_id.split(":")
    if len(parts) > 3 and parts[-2] == "slab":
        return parts[-3].upper()
    sheet = str(candidate.get("sheet_ref") or "")
    return sheet.rsplit("-", 1)[-1].upper() if "-" in sheet else "UNKNOWN"


def _revision_of(candidate: Mapping[str, Any]) -> str:
    candidate_id = str(candidate.get("candidate_group_id") or "")
    parts = candidate_id.split(":")
    return parts[1] if len(parts) > 1 else "unknown"


def _refs(values: Iterable[Any]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = str(value or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        result.append(text)
    return result


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        raise FileNotFoundError(f"missing slab projection source: {path}")
    rows: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            text = line.strip()
            if text:
                rows.append(json.loads(text))
    return rows


def _write_jsonl(path: Path, rows: Sequence[Mapping[str, Any]]) -> None:
    with path.open("w", encoding="utf-8") as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
