"""Recompute underlay coverage with plot-reachable denominators.

Reads existing LibreDWG raw + sheet-packages. Does not rebuild CAD-IR,
re-parse DWGs, or render unless the caller asks.
"""

from __future__ import annotations

import json
import math
import os
import random
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence

from cdm_ir.audit.plot_reachability import (
    INVISIBLE_FLAGGED,
    LAYER_FROZEN_OFF,
    LAYER_NO_PLOT,
    LIBRARY_DEFINITION,
    SHEET_REACHABLE,
    ObjectClass,
    _classify_facts,
    _compact_fact,
    classify_objects,
    object_handle,
    summarize_classifications,
)

PAINTABLE = frozenset(
    {
        "LINE",
        "LWPOLYLINE",
        "POLYLINE",
        "CIRCLE",
        "ARC",
        "SOLID",
        "HATCH",
        "TEXT",
        "MTEXT",
        "ATTRIB",
        "ATTDEF",
        "POINT",
        "SPLINE",
        "ELLIPSE",
    }
)
TEXT_DXF = frozenset({"TEXT", "MTEXT", "ATTRIB", "ATTDEF"})
COMPILER_ROOT = Path(__file__).resolve().parents[2]
OUTPUTS = COMPILER_ROOT / "outputs"
EXAMPLE_PLOT_PROFILE = COMPILER_ROOT / "examples" / "Y-7" / "plot_coverage.json"
ATTRIB_OWNER_CHAIN_NOTE = (
    "Owner-chain ATTRIB: INSERT-owned ATTRIB inherit the INSERT's space/block "
    "reachability. Pre-fix numerator excluded already-painted ATTRIB "
    "(architecture 141, structure 66) because one-hop owner lookup stopped at INSERT."
)
PLOT_COVERAGE_DESCRIPTION = (
    "Plot-reachability coverage. Headline rate is 临摹已画 / 出图可达 "
    "(painted / plot-reachable), not whole-DWG parse rate. The gap to "
    "whole-book counts is library stock (e.g. DGN linestyle parts, "
    "never-inserted 3D blocks) and out-of-frame entities that no CAD plot "
    "would draw either. Closure follows INSERT reference closure plus "
    "owner/attachment chains (ATTRIB via ownerhandle / attribs / "
    "first_attrib..last_attrib)."
)


def pct(num: int | float, den: int | float) -> float | None:
    if not den:
        return None
    return round(100.0 * float(num) / float(den), 4)


def package_join_payload(
    on_sheet: set[str],
    reachable_handles: set[str],
    n_reachable: int,
) -> dict[str, Any]:
    """Package membership join. Not raw-bbox-inside-frame."""

    inter = on_sheet & reachable_handles
    n_inter = len(inter)
    return {
        "definition": "unique sheet-package handle membership, not raw-bbox-inside-frame",
        "n_on_any_sheet_package": len(on_sheet),
        "n_plot_reachable_entities": n_reachable,
        "n_on_sheet_intersect_reachable": n_inter,
        "n_on_sheet_minus_reachable": len(on_sheet) - n_inter,
        "n_reachable_minus_on_sheet": n_reachable - n_inter,
        "pct_on_sheet_intersect_over_reachable": pct(n_inter, n_reachable),
    }


def painted_subset_payload(
    presenter_painted: set[str],
    reachable_handles: set[str],
) -> dict[str, Any]:
    """Invariant painted ⊆ reachable. Intersection is the coverage numerator."""

    leaked = presenter_painted - reachable_handles
    return {
        "painted_subset_of_reachable": not leaked,
        "n_presenter_painted_all": len(presenter_painted),
        "n_painted_in_reachable": len(presenter_painted & reachable_handles),
        "n_painted_minus_reachable": len(leaked),
    }


def _never_inserted_headers(rows: Sequence[ObjectClass]) -> set[str]:
    return {
        row.handle
        for row in rows
        if row.dxf == "BLOCK_HEADER"
        and row.handle
        and not row.evidence.get("is_space")
        and not row.evidence.get("insert_reachable")
    }


def unused_inventory(
    rows: Sequence[ObjectClass],
    *,
    project: str,
    q6_i_split: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Library leftovers from INSERT closure + 3DFACE ownership. Names are evidence."""

    headers = _never_inserted_headers(rows)
    owned: dict[str, Counter[str]] = defaultdict(Counter)
    name_of = {
        row.handle: str(row.evidence.get("block_name") or "")
        for row in rows
        if row.dxf == "BLOCK_HEADER" and row.handle
    }
    for row in rows:
        if row.category != LIBRARY_DEFINITION:
            continue
        owner = str((row.evidence or {}).get("owner_handle") or "")
        if owner in headers:
            owned[owner][row.dxf] += 1
    face_headers = [handle for handle, counts in owned.items() if counts.get("3DFACE")]
    name_evidence: Counter[str] = Counter()
    for handle in face_headers:
        name = name_of.get(handle) or ""
        leaf = name.rsplit("$", 1)[-1] if name else ""
        name_evidence[leaf or name or "(empty)"] += sum(owned[handle].values())
    dgn_kinds = {"LINE", "ELLIPSE", "SPLINE"}
    dgn_headers = [
        handle
        for handle, counts in owned.items()
        if counts and set(counts) <= dgn_kinds
    ]
    payload: dict[str, Any] = {
        "tianzheng_3d_never_inserted": {
            "identity": (
                "never-inserted BLOCK_HEADER that owns at least one 3DFACE; "
                "names are evidence only"
            ),
            "n_headers": len(face_headers),
            "n_drawable": sum(sum(owned[handle].values()) for handle in face_headers),
            "n_3dface": sum(int(owned[handle].get("3DFACE") or 0) for handle in face_headers),
            "name_evidence_drawable": name_evidence.most_common(12),
        },
        "dgn_linestyle_symbol_drawable": {
            "identity": (
                "never-inserted headers whose library members are only "
                "LINE/ELLIPSE/SPLINE (UNKNOWN_OBJ LSSYMBOLCOMPONENT / AcDgnLS)"
            ),
            "n_headers": len(dgn_headers),
            "n_drawable": sum(sum(owned[handle].values()) for handle in dgn_headers),
        },
    }
    if q6_i_split:
        payload["q6_i_split_from_unused_census"] = dict(q6_i_split)
    return payload


def coverage_headline(payload: Mapping[str, Any]) -> dict[str, Any]:
    if payload.get("kind") == "underlay-data-coverage-v2":
        projects = payload.get("projects") or {}
        compact = {}
        for name, row in projects.items():
            if not isinstance(row, Mapping):
                continue
            compact[name] = {
                "n_plot_reachable_entities": row.get("n_plot_reachable_entities"),
                "painted": row.get("painted"),
                "handled": row.get("handled"),
                "pct_painted_over_plot_reachable": row.get("pct_painted_over_plot_reachable"),
                "n_presenter_painted_all": row.get("n_presenter_painted_all"),
                "by_category": row.get("by_category"),
                "n_library_definition": row.get("n_library_definition"),
                "n_unpainted_reachable": row.get("n_unpainted_reachable"),
                "handled_skip_reasons": row.get("handled_skip_reasons"),
            }
        return {"summary_table": payload.get("summary_table"), "projects": compact}
    return {
        "n_plot_reachable_entities": payload.get("n_plot_reachable_entities"),
        "painted": payload.get("painted"),
        "handled": payload.get("handled"),
        "pct_painted_over_plot_reachable": payload.get("pct_painted_over_plot_reachable")
        or payload.get("parse_rate"),
        "n_presenter_painted_all": payload.get("n_presenter_painted_all"),
        "by_category": payload.get("by_category"),
        "n_library_definition": payload.get("n_library_definition"),
        "n_on_any_sheet_package": payload.get("n_on_any_sheet_package"),
        "n_unpainted_reachable": payload.get("n_unpainted_reachable"),
        "handled_skip_reasons": payload.get("handled_skip_reasons"),
        "justification_counts": payload.get("justification_counts"),
        "n_sampled": payload.get("n_sampled"),
    }


def load_revisions(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    prev = json.loads(path.read_text(encoding="utf-8"))
    existing = list(prev.get("revisions") or [])
    if existing:
        return existing
    return [{"note": ATTRIB_OWNER_CHAIN_NOTE, "headline": coverage_headline(prev)}]


def iter_raw_objects(path: str | Path) -> Iterator[dict[str, Any]]:
    """Yield LibreDWG ``OBJECTS`` records without ``json.loads`` of the whole file."""

    source = Path(path)
    decoder = json.JSONDecoder()
    chunk_size = 1 << 20
    with source.open("r", encoding="utf-8") as stream:
        buf = ""

        def read_more() -> bool:
            nonlocal buf
            chunk = stream.read(chunk_size)
            if not chunk:
                return False
            buf += chunk
            return True

        marker = '"OBJECTS"'
        while marker not in buf:
            if not read_more():
                raise ValueError(f"LibreDWG raw has no OBJECTS: {source}")
        buf = buf[buf.find(marker) + len(marker) :]
        while True:
            buf = buf.lstrip()
            if buf.startswith(":"):
                buf = buf[1:]
                break
            if not read_more():
                raise ValueError(f"LibreDWG raw has no OBJECTS array: {source}")
        while True:
            buf = buf.lstrip()
            if buf.startswith("["):
                buf = buf[1:]
                break
            if not read_more():
                raise ValueError(f"LibreDWG raw has no OBJECTS array: {source}")
        while True:
            while True:
                buf = buf.lstrip()
                if buf.startswith("]"):
                    return
                if buf.startswith(","):
                    buf = buf[1:]
                    continue
                if buf:
                    break
                if not read_more():
                    return
            while True:
                try:
                    obj, end = decoder.raw_decode(buf)
                    break
                except json.JSONDecodeError:
                    if not read_more():
                        raise ValueError(
                            f"LibreDWG raw OBJECTS truncated: {source}"
                        ) from None
            if isinstance(obj, dict):
                yield obj
            buf = buf[end:]


def load_raw_objects(path: str | Path) -> list[dict[str, Any]]:
    return [item for item in iter_raw_objects(path)]


def _xy(point: Any) -> tuple[float, float] | None:
    if isinstance(point, Mapping) and "x" in point and "y" in point:
        return float(point["x"]), float(point["y"])
    if isinstance(point, (list, tuple)) and len(point) >= 2:
        try:
            return float(point[0]), float(point[1])
        except (TypeError, ValueError):
            return None
    return None


def _bbox_of(points: Sequence[Any]) -> tuple[float, float, float, float] | None:
    xs: list[float] = []
    ys: list[float] = []
    for point in points:
        xy = _xy(point)
        if xy is None:
            continue
        xs.append(xy[0])
        ys.append(xy[1])
    if not xs:
        return None
    return (min(xs), min(ys), max(xs), max(ys))


def raw_bbox(record: Mapping[str, Any]) -> tuple[float, float, float, float] | None:
    dxf = str(record.get("entity") or record.get("object") or "")
    if dxf == "LINE":
        return _bbox_of([record.get("start"), record.get("end")])
    if dxf in {"LWPOLYLINE", "POLYLINE"}:
        return _bbox_of(record.get("points") or record.get("vertices") or [])
    if dxf in {"CIRCLE", "ARC"}:
        center = _xy(record.get("center"))
        try:
            radius = float(record.get("radius") or 0.0)
        except (TypeError, ValueError):
            radius = 0.0
        if center is None:
            return None
        return (center[0] - radius, center[1] - radius, center[0] + radius, center[1] + radius)
    if dxf == "ELLIPSE":
        center = _xy(record.get("center"))
        major = _xy(record.get("sm_axis") or record.get("major_axis") or record.get("major"))
        if center is None or major is None:
            return None
        try:
            ratio = float(
                record.get("axis_ratio")
                or record.get("radius_ratio")
                or record.get("minor_ratio")
                or 1.0
            )
        except (TypeError, ValueError):
            ratio = 1.0
        mx, my = major
        nx, ny = -my * ratio, mx * ratio
        return _bbox_of(
            [
                (center[0] + mx + nx, center[1] + my + ny),
                (center[0] + mx - nx, center[1] + my - ny),
                (center[0] - mx + nx, center[1] - my + ny),
                (center[0] - mx - nx, center[1] - my - ny),
            ]
        )
    if dxf in TEXT_DXF:
        return _bbox_of([record.get("ins_pt"), record.get("alignment_pt"), record.get("insertion_pt")])
    if dxf == "INSERT":
        return _bbox_of([record.get("ins_pt")])
    if dxf == "POINT":
        return _bbox_of([record.get("point"), record.get("position"), (record.get("x"), record.get("y"))])
    if dxf in {"SOLID", "3DFACE", "WIPEOUT"}:
        box = _bbox_of(
            [record.get("corner1"), record.get("corner2"), record.get("corner3"), record.get("corner4")]
        )
        return box or _bbox_of(record.get("points") or [])
    if dxf == "SPLINE":
        pts = list(record.get("ctrl_pts") or record.get("control_points") or [])
        pts += list(record.get("fit_pts") or record.get("fit_points") or record.get("points") or [])
        return _bbox_of(pts)
    if dxf.startswith("DIMENSION"):
        return _bbox_of(
            [
                record.get("def_pt"),
                record.get("text_midpt"),
                record.get("xline1_pt"),
                record.get("xline2_pt"),
                record.get("clone_ins_pt"),
            ]
        )
    if dxf == "HATCH":
        pts: list[Any] = []
        for path in record.get("paths") or []:
            if not isinstance(path, Mapping):
                continue
            for node in path.get("polyline_paths") or []:
                if isinstance(node, Mapping):
                    pts.append(node.get("point") or node.get("pt"))
                else:
                    pts.append(node)
            pts.extend(path.get("points") or [])
            for seg in path.get("segs") or []:
                if not isinstance(seg, Mapping):
                    continue
                pts.append(seg.get("first_endpoint"))
                pts.append(seg.get("second_endpoint"))
                pts.append(seg.get("center"))
        return _bbox_of(pts)
    return None


def has_drawable_geometry(record: Mapping[str, Any]) -> bool:
    dxf = str(record.get("entity") or record.get("object") or "")
    if dxf == "INSERT":
        return False
    if dxf.startswith("DIMENSION"):
        return True
    if dxf in TEXT_DXF:
        text = str(record.get("text_value") or record.get("text") or record.get("user_text") or "")
        try:
            height = float(record.get("height") or record.get("text_height") or 0.0)
        except (TypeError, ValueError):
            height = 0.0
        return bool(text.strip()) and height > 0
    return raw_bbox(record) is not None


def _bbox_center(box: tuple[float, float, float, float]) -> tuple[float, float]:
    return ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0)


def _contains(box: Sequence[float], point: tuple[float, float]) -> bool:
    return box[0] <= point[0] <= box[2] and box[1] <= point[1] <= box[3]


def load_sheet_index(packages_dir: Path) -> dict[str, Any]:
    on_sheet: set[str] = set()
    frames: list[tuple[str, list[float]]] = []
    insert_children: dict[str, list[str]] = defaultdict(list)
    insert_instances: dict[str, list[str]] = defaultdict(list)
    instance_handle: dict[str, str] = {}
    instance_dxf: dict[str, str] = {}
    for path in sorted(packages_dir.glob("sheet-package-*.json")):
        sheet = json.loads(path.read_text(encoding="utf-8"))
        drawing = str(sheet.get("drawing_number") or path.stem.removeprefix("sheet-package-"))
        frame = sheet.get("frame_bbox")
        if isinstance(frame, list) and len(frame) == 4:
            frames.append((drawing, [float(v) for v in frame]))
        for entity in sheet.get("entities") or []:
            handle = object_handle(entity.get("handle"))
            instance = str(entity.get("instance_id") or "")
            dxf = str(entity.get("dxf") or "")
            if handle:
                on_sheet.add(handle)
            if instance:
                instance_handle[instance] = handle
                instance_dxf[instance] = dxf
                if dxf == "INSERT" and handle:
                    insert_instances[handle].append(instance)
            parent = str(entity.get("parent_instance_id") or "")
            if parent and handle:
                insert_children[parent].append(handle)
    return {
        "on_sheet": on_sheet,
        "frames": frames,
        "insert_children": dict(insert_children),
        "insert_instances": dict(insert_instances),
        "instance_handle": instance_handle,
        "instance_dxf": instance_dxf,
    }


def _insert_has_painted_children(
    handle: str,
    sheets: Mapping[str, Any],
    painted: set[str],
) -> bool:
    for instance in sheets["insert_instances"].get(handle, ()):
        for child in sheets["insert_children"].get(instance, ()):
            if child in painted:
                return True
            if _insert_has_painted_children(child, sheets, painted):
                return True
        prefix = instance + "/"
        for other, hid in sheets["instance_handle"].items():
            if other.startswith(prefix) and hid in painted:
                return True
    return False


def justify_unpainted(
    row: ObjectClass,
    *,
    extra: Mapping[str, Any],
    sheets: Mapping[str, Any],
    painted: set[str],
    presenter_skips: Mapping[str, set[str]] | None = None,
) -> dict[str, Any]:
    handle = row.handle
    evidence = dict(row.evidence)
    evidence.update(
        {
            "dxf": row.dxf,
            "invisible": extra.get("invisible"),
            "layer_flag0": extra.get("layer_flag0"),
            "layer_name": extra.get("layer_name"),
            "on_sheet_package": handle in sheets["on_sheet"],
            "has_geometry": extra.get("has_geometry"),
            "bbox": extra.get("bbox"),
        }
    )
    skips = presenter_skips or {}
    if row.handle in skips.get("duplicate", ()):
        return {"reason": "duplicate_dropped_exploded_text", "justified": True, "evidence": evidence}
    if row.category == INVISIBLE_FLAGGED:
        return {"reason": "invisible_flagged", "justified": True, "evidence": evidence}
    if row.category == LAYER_NO_PLOT:
        return {"reason": "layer_no_plot", "justified": True, "evidence": evidence}
    if row.category == LAYER_FROZEN_OFF:
        return {"reason": "layer_frozen_off", "justified": True, "evidence": evidence}
    if row.dxf == "VIEWPORT":
        return {"reason": "viewport", "justified": True, "evidence": evidence}
    if handle not in sheets["on_sheet"]:
        box = extra.get("bbox")
        if box:
            center = _bbox_center(tuple(box))
            inside = [drawing for drawing, frame in sheets["frames"] if _contains(frame, center)]
            evidence["frame_hits"] = inside
        if row.dxf == "INSERT":
            evidence["note"] = (
                "INSERT is never painted. L2 membership uses the occurrence bbox, "
                "not the insertion point. Children that land on sheets are packaged."
            )
            return {"reason": "insert_not_in_sheet_cut", "justified": True, "evidence": evidence}
        if box:
            if not evidence.get("frame_hits"):
                return {"reason": "outside_title_frames", "justified": True, "evidence": evidence}
            return {
                "reason": "in_frame_missing_from_package",
                "justified": False,
                "evidence": evidence,
            }
        return {"reason": "empty_or_no_geom", "justified": True, "evidence": evidence}
    if row.dxf == "INSERT":
        children_painted = _insert_has_painted_children(handle, sheets, painted)
        evidence["children_painted"] = children_painted
        evidence["n_package_instances"] = len(sheets["insert_instances"].get(handle, ()))
        return {
            "reason": "insert_placeholder",
            "justified": bool(children_painted or sheets["insert_instances"].get(handle)),
            "evidence": evidence,
        }
    if not extra.get("has_geometry") and not row.dxf.startswith("DIMENSION"):
        return {"reason": "empty_geometry", "justified": True, "evidence": evidence}
    if row.dxf not in PAINTABLE and not row.dxf.startswith("DIMENSION"):
        return {
            "reason": "unsupported_dxf",
            "justified": False,
            "evidence": evidence,
        }
    return {"reason": "unjustified_unpainted", "justified": False, "evidence": evidence}


def extract_extras(
    objects: Sequence[Mapping[str, Any]],
    rows: Sequence[ObjectClass],
) -> dict[str, dict[str, Any]]:
    layers = {
        object_handle(item.get("handle")): item
        for item in objects
        if str(item.get("object") or item.get("entity") or "") == "LAYER"
    }
    extras: dict[str, dict[str, Any]] = {}
    for row, record in zip(rows, objects):
        layer = layers.get(object_handle(record.get("layer")), {})
        extras[row.object_id] = {
            "invisible": record.get("invisible"),
            "flags": record.get("flags"),
            "layer_name": str(layer.get("name") or ""),
            "layer_flag0": layer.get("flag0"),
            "bbox": raw_bbox(record),
            "has_geometry": has_drawable_geometry(record),
            "insert_target": object_handle(record.get("block_header")) if row.dxf == "INSERT" else "",
        }
    return extras


def collect_presenter_painted(
    project: str,
    *,
    output_root: str | Path | None = None,
) -> tuple[set[str], dict[str, set[str]]]:
    """Unique raw handles `_paint_occurrence` actually drew. No PNG."""

    import matplotlib

    matplotlib.use("Agg")

    from cdm_ir.core.facts import load_cad_facts
    from cdm_ir.preview.cad_fonts import header_ltscale
    from cdm_ir.preview.cli import _cad_ir_root, _libredwg_raw_path, list_sheet_drawings
    from cdm_ir.preview.sheet_underlay import (
        SheetUnderlay,
        _append_label,
        _drop_exploded_mtext_copies,
        _index_raw_tables,
        _index_tables,
        _lookup_raw,
        _paint_occurrence,
        index_libredwg_raw,
        load_libredwg_document,
        load_sheet_package,
    )
    from cdm_ir.preview.style import PresenterStyle
    import cdm_ir.preview.sheet_underlay as su

    root = Path(output_root) if output_root is not None else OUTPUTS / project
    cad_ir = _cad_ir_root(root)
    raw_path = _libredwg_raw_path(cad_ir)
    facts = load_cad_facts(cad_ir)
    records, header = load_libredwg_document(raw_path)
    layers, ltypes, styles, children = _index_tables(facts.objects)
    raw_by_ordinal, raw_by_handle = index_libredwg_raw(records)
    raw_layers, raw_ltypes, raw_styles = _index_raw_tables(records)
    tables = {
        "layers": layers,
        "ltypes": ltypes,
        "styles": styles,
        "children": children,
        "raw_by_handle": raw_by_handle,
        "raw_by_ordinal": raw_by_ordinal,
        "raw_layers": raw_layers,
        "raw_ltypes": raw_ltypes,
        "raw_styles": raw_styles,
        "drawing_ltscale": float(header_ltscale(header) or 1.0),
        "presenter": PresenterStyle(),
    }
    by_path = {
        str(item.get("occurrence_path") or ""): item
        for item in facts.occurrences
        if item.get("occurrence_path")
    }
    painted: set[str] = set()
    skip_unique: dict[str, set[str]] = defaultdict(set)
    current: dict[str, str] = {"handle": ""}
    original_append = _append_label

    def tracked_append(underlay, label, **kwargs):
        payload = dict(label)
        payload["_handle"] = current["handle"]
        return original_append(underlay, payload, **kwargs)

    su._append_label = tracked_append
    try:
        packages_dir = root / "sheet-packages"
        for drawing in list_sheet_drawings(packages_dir):
            sheet = load_sheet_package(packages_dir, drawing)
            underlay = SheetUnderlay(
                skipped={
                    "missing_occurrence": 0,
                    "not_on_sheet": 0,
                    "empty": 0,
                    "invisible": 0,
                    "no_plot": 0,
                    "frozen": 0,
                    "layer_off": 0,
                    "duplicate": 0,
                },
                counts={
                    "line": 0,
                    "polyline": 0,
                    "circle": 0,
                    "arc": 0,
                    "fill": 0,
                    "hatch": 0,
                    "text": 0,
                    "dimension": 0,
                },
            )
            selected = []
            for entity in sheet.get("entities") or ():
                occurrence = by_path.get(str(entity.get("instance_id") or ""))
                if occurrence is None:
                    continue
                selected.append((occurrence, str(entity.get("layer") or ""), entity))
            package_objects = {str(item.get("object") or "") for item, _h, _e in selected}
            sheet_painted: set[str] = set()
            for occurrence, layer_hint, entity in selected:
                source = facts.objects_by_ref.get(str(occurrence.get("object") or ""), {})
                raw = _lookup_raw(source, raw_by_handle, raw_by_ordinal) or {}
                handle = object_handle(entity.get("handle") or raw.get("handle") or source.get("handle"))
                before_counts = dict(underlay.counts)
                before_skipped = dict(underlay.skipped)
                current["handle"] = handle
                _paint_occurrence(
                    underlay,
                    facts,
                    occurrence,
                    tables=tables,
                    layer_hint=layer_hint,
                    package_objects=package_objects,
                )
                current["handle"] = ""
                if sum(int(v or 0) for v in underlay.counts.values()) > sum(
                    int(v or 0) for v in before_counts.values()
                ):
                    if handle:
                        sheet_painted.add(handle)
                elif handle:
                    for key, value in underlay.skipped.items():
                        if int(value or 0) > int(before_skipped.get(key) or 0):
                            skip_unique[key].add(handle)
                            break
            labels_before = list(underlay.labels)
            _drop_exploded_mtext_copies(underlay)
            kept = {item.get("_handle") for item in underlay.labels if item.get("_handle")}
            for item in labels_before:
                handle = item.get("_handle")
                if handle and handle not in kept:
                    sheet_painted.discard(str(handle))
                    skip_unique["duplicate"].add(str(handle))
            painted |= sheet_painted
    finally:
        su._append_label = original_append
    return painted, dict(skip_unique)


def infer_painted(
    rows: Sequence[ObjectClass],
    extras: Mapping[str, dict[str, Any]],
    sheets: Mapping[str, Any],
) -> set[str]:
    painted: set[str] = set()
    on_sheet = sheets["on_sheet"]
    for row in rows:
        if row.category != SHEET_REACHABLE:
            continue
        if row.handle not in on_sheet:
            continue
        if row.dxf == "INSERT":
            continue
        extra = extras.get(row.object_id) or {}
        if row.dxf.startswith("DIMENSION"):
            painted.add(row.handle)
            continue
        if extra.get("has_geometry") and (row.dxf in PAINTABLE or row.dxf.startswith("DIMENSION")):
            painted.add(row.handle)
    return painted


def classify_raw_file(
    path: str | Path,
) -> tuple[list[ObjectClass], dict[str, dict[str, Any]]]:
    """One streaming pass: compact facts + extras, never keep the full OBJECTS list."""

    facts: list[dict[str, Any]] = []
    extras_partial: list[dict[str, Any]] = []
    layers: dict[str, dict[str, Any]] = {}
    for ordinal, record in enumerate(iter_raw_objects(path)):
        fact = _compact_fact(ordinal, record)
        facts.append(fact)
        handle = str(fact["handle"] or "")
        if fact["dxf"] == "LAYER" and handle:
            layers[handle] = {
                "name": str(record.get("name") or ""),
                "flag0": record.get("flag0"),
            }
        extras_partial.append(
            {
                "invisible": record.get("invisible"),
                "flags": record.get("flags"),
                "layer_handle": object_handle(record.get("layer")),
                "bbox": raw_bbox(record),
                "has_geometry": has_drawable_geometry(record),
                "insert_target": (
                    object_handle(record.get("block_header"))
                    if fact["dxf"] == "INSERT"
                    else ""
                ),
            }
        )
    rows = _classify_facts(facts, {})
    extras: dict[str, dict[str, Any]] = {}
    for row, extra in zip(rows, extras_partial):
        layer = layers.get(str(extra.get("layer_handle") or ""), {})
        extras[row.object_id] = {
            "invisible": extra["invisible"],
            "flags": extra["flags"],
            "layer_name": str(layer.get("name") or ""),
            "layer_flag0": layer.get("flag0"),
            "bbox": extra["bbox"],
            "has_geometry": extra["has_geometry"],
            "insert_target": extra["insert_target"],
        }
    return rows, extras


def discover_raw_path(output_root: str | Path) -> Path:
    """Locate ``raw/libredwg.json`` from workspace paths (streaming unit entry)."""

    from cdm_ir.documents.partition import first_existing_raw_libredwg
    from cdm_ir.pipeline.context import load_workspace_payload

    destination = Path(output_root).expanduser().resolve()
    payload = load_workspace_payload(destination)
    paths = payload.get("paths") or {}
    found = first_existing_raw_libredwg(
        paths.get("libredwg"), paths.get("libredwg_cad_ir")
    )
    if found is not None:
        return Path(found)
    raise FileNotFoundError(f"LibreDWG raw not found for {destination}")


def run_plot_coverage(
    output_root: str | Path,
    *,
    raw_path: str | Path | None = None,
    packages_dir: str | Path | None = None,
    previews_manifest: str | Path | None = None,
    report_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Classify plot-reachability for one project and write ``audit/plot-coverage.json``.

    Reads raw OBJECTS as a stream. Painted/handled and the honest parse rate
    (painted / plot_reachable) are included only when a previews manifest exists.
    """

    from cdm_ir.core.io import write_json

    destination = Path(output_root).expanduser().resolve()
    project = destination.name
    raw = Path(raw_path) if raw_path is not None else discover_raw_path(destination)
    packages = (
        Path(packages_dir)
        if packages_dir is not None
        else destination / "sheet-packages"
    )
    if not packages.is_dir():
        raise FileNotFoundError(f"缺少 L2 切页目录: {packages}")
    manifest_path = (
        Path(previews_manifest)
        if previews_manifest is not None
        else destination / "previews" / "manifest.json"
    )
    out_dir = Path(report_dir) if report_dir is not None else destination / "audit"
    rows, extras = classify_raw_file(raw)
    summary = summarize_classifications(rows)
    sheets = load_sheet_index(packages)
    n_reachable = int(summary["n_plot_reachable_entities"])
    reachable_handles = {row.handle for row in rows if row.plot_reachable and row.handle}
    coverage_path = out_dir / "plot-coverage.json"
    revisions = load_revisions(coverage_path)
    report: dict[str, Any] = {
        "kind": "plot-coverage",
        "description": PLOT_COVERAGE_DESCRIPTION,
        "project": project,
        "raw_path": str(raw),
        "classifier": "cdm_ir.audit.plot_reachability",
        "n_objects": summary["n_objects"],
        "n_entities": summary["n_entities"],
        "n_plot_reachable_entities": n_reachable,
        "by_category": summary["by_category"],
        "n_library_definition": summary["n_library_definition"],
        "n_machinery": summary["n_machinery"],
        "n_tables_referenced_by_reachable": summary["n_tables_referenced_by_reachable"],
        "n_on_any_sheet_package": len(sheets["on_sheet"]),
        "package_join": package_join_payload(
            set(sheets["on_sheet"]), reachable_handles, n_reachable
        ),
        "unused_inventory": unused_inventory(rows, project=project),
        "previews_manifest": str(manifest_path) if manifest_path.is_file() else None,
        "painted": None,
        "handled": None,
        "pct_painted_over_plot_reachable": None,
        "parse_rate": None,
    }
    if revisions:
        report["revisions"] = revisions
    if manifest_path.is_file():
        presenter_painted, presenter_skips = collect_presenter_painted(
            project, output_root=destination
        )
        invariant = painted_subset_payload(presenter_painted, reachable_handles)
        painted = presenter_painted & reachable_handles
        if not painted:
            painted = infer_painted(rows, extras, sheets)
        unpainted = [row for row in rows if row.plot_reachable and row.handle not in painted]
        handled_ids: set[str] = set(painted)
        handled_reasons: Counter[str] = Counter()
        for row in unpainted:
            verdict = justify_unpainted(
                row,
                extra=extras.get(row.object_id) or {},
                sheets=sheets,
                painted=painted,
                presenter_skips=presenter_skips,
            )
            if verdict["justified"]:
                handled_ids.add(row.handle)
                handled_reasons[str(verdict["reason"])] += 1
        n_painted = len(painted)
        n_handled = len(handled_ids)
        report.update(
            {
                "painted": n_painted,
                "handled": n_handled,
                "pct_painted_over_plot_reachable": pct(n_painted, n_reachable),
                "parse_rate": pct(n_painted, n_reachable),
                "n_presenter_painted_all": len(presenter_painted),
                "paint_source": "sheet_underlay._paint_occurrence ∩ plot_reachable",
                "painted_subset_of_reachable": invariant["painted_subset_of_reachable"],
                "n_painted_minus_reachable": invariant["n_painted_minus_reachable"],
                "handled_skip_reasons": dict(handled_reasons),
                "n_unpainted_reachable": len(unpainted),
            }
        )
    write_json(coverage_path, report)
    return report


audit_plot_coverage = run_plot_coverage


def sample_skips(
    items: Sequence[dict[str, Any]],
    *,
    minimum: int = 200,
    seed: int = 20260817,
) -> list[dict[str, Any]]:
    rng = random.Random(seed)
    by_reason: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in items:
        by_reason[str(item["reason"])].append(item)
    reasons = sorted(by_reason)
    if not reasons:
        return []
    per = max(1, math.ceil(minimum / len(reasons)))
    chosen: list[dict[str, Any]] = []
    leftover: list[dict[str, Any]] = []
    for reason in reasons:
        pool = list(by_reason[reason])
        rng.shuffle(pool)
        take = pool[:per]
        chosen.extend(take)
        leftover.extend(pool[per:])
    rng.shuffle(leftover)
    if len(chosen) < minimum:
        chosen.extend(leftover[: minimum - len(chosen)])
    return chosen[: max(minimum, len(chosen))]


def audit_project(
    project: str,
    *,
    raw_path: str | Path,
    packages_dir: str | Path,
    old_row: Mapping[str, Any] | None = None,
    q6_i_split: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    objects = load_raw_objects(raw_path)
    rows = classify_objects(objects)
    extras = extract_extras(objects, rows)
    del objects
    summary = summarize_classifications(rows)
    sheets = load_sheet_index(Path(packages_dir))
    print(f"   presenter paint {project}", flush=True)
    presenter_painted, presenter_skips = collect_presenter_painted(project)
    reachable = [row for row in rows if row.plot_reachable]
    reachable_handles = {row.handle for row in reachable}
    invariant = painted_subset_payload(presenter_painted, reachable_handles)
    painted = presenter_painted & reachable_handles
    if not painted:
        painted = infer_painted(rows, extras, sheets)
    unpainted = [row for row in reachable if row.handle not in painted]
    justifications: list[dict[str, Any]] = []
    for row in unpainted:
        verdict = justify_unpainted(
            row,
            extra=extras.get(row.object_id) or {},
            sheets=sheets,
            painted=painted,
            presenter_skips=presenter_skips,
        )
        justifications.append(
            {
                "handle": row.handle,
                "ordinal": row.ordinal,
                "dxf": row.dxf,
                "category": row.category,
                **verdict,
            }
        )
    # INSERT placeholders whose children painted count as handled, not painted.
    handled_reasons = Counter()
    handled_ids: set[str] = set(painted)
    unjustified: list[dict[str, Any]] = []
    for item in justifications:
        if item["justified"]:
            handled_ids.add(item["handle"])
            handled_reasons[item["reason"]] += 1
        else:
            unjustified.append(item)
    n_reachable = summary["n_plot_reachable_entities"]
    n_painted = len(painted)
    n_handled = len(handled_ids)
    old = dict(old_row or {})
    reachable_handles = {row.handle for row in reachable if row.handle}
    return {
        "project": project,
        "raw_path": str(raw_path),
        "classifier": "cdm_ir.audit.plot_reachability",
        "n_objects": summary["n_objects"],
        "n_entities": summary["n_entities"],
        "n_plot_reachable_entities": n_reachable,
        "painted": n_painted,
        "handled": n_handled,
        "pct_painted_over_plot_reachable": pct(n_painted, n_reachable),
        "pct_handled_over_plot_reachable": pct(n_handled, n_reachable),
        "pct_painted_over_drawable_entities_raw": old.get("pct_painted_over_drawable_entities"),
        "pct_painted_over_entities_raw": old.get("pct_painted_over_entities"),
        "old_n_drawable_entities": old.get("n_drawable_entities"),
        "old_n_painted": old.get("painted") or old.get("n_painted"),
        "n_presenter_painted_all": len(presenter_painted),
        "paint_source": "sheet_underlay._paint_occurrence ∩ plot_reachable",
        "painted_subset_of_reachable": invariant["painted_subset_of_reachable"],
        "n_painted_minus_reachable": invariant["n_painted_minus_reachable"],
        "by_category": summary["by_category"],
        "n_library_definition": summary["n_library_definition"],
        "n_machinery": summary["n_machinery"],
        "n_tables_referenced_by_reachable": summary["n_tables_referenced_by_reachable"],
        "n_on_any_sheet_package": len(sheets["on_sheet"]),
        "package_join": package_join_payload(
            set(sheets["on_sheet"]), reachable_handles, n_reachable
        ),
        "unused_inventory": unused_inventory(
            rows, project=project, q6_i_split=q6_i_split
        ),
        "handled_skip_reasons": dict(handled_reasons),
        "n_unpainted_reachable": len(unpainted),
        "n_unjustified": len(unjustified),
        "unjustified_dxf": Counter(item["dxf"] for item in unjustified).most_common(20),
        "unjustified_samples": unjustified[:40],
        "skip_audit": {
            "n_unpainted_reachable": len(unpainted),
            "justification_counts": dict(Counter(item["reason"] for item in justifications)),
            "n_sampled": 0,
            "n_unjustified_in_sample": 0,
            "samples": [],
        },
        "_justifications": justifications,
        "_painted": painted,
    }


def attach_skip_sample(report: dict[str, Any], *, minimum: int = 200) -> dict[str, Any]:
    justifications = list(report.pop("_justifications", []))
    report.pop("_painted", None)
    samples = sample_skips(justifications, minimum=minimum)
    unjustified_in_sample = [item for item in samples if not item["justified"]]
    report["skip_audit"] = {
        "n_unpainted_reachable": report["n_unpainted_reachable"],
        "justification_counts": report["handled_skip_reasons"],
        "reason_counts_all_unpainted": dict(Counter(item["reason"] for item in justifications)),
        "n_sampled": len(samples),
        "n_unjustified_in_sample": len(unjustified_in_sample),
        "all_sampled_justified": not unjustified_in_sample,
        "samples": samples,
    }
    return report


def raw_path_for(project: str, *, outputs: Path | None = None) -> Path:
    root = outputs if outputs is not None else OUTPUTS
    workspace = root / project / "workspace.json"
    payload = json.loads(workspace.read_text(encoding="utf-8"))
    libredwg = Path(str((payload.get("paths") or {}).get("libredwg") or ""))
    raw = libredwg / "raw" / "libredwg.json"
    if not raw.is_file():
        raise FileNotFoundError(f"LibreDWG raw not found: {raw}")
    return raw


def _split_ids(raw: str) -> tuple[str, ...]:
    return tuple(item.strip() for item in raw.replace(",", ":").split(":") if item.strip())


def _as_path(value: str | Path, *, base: Path) -> Path:
    path = Path(value)
    if path.is_absolute():
        return path
    return (base / path).resolve()


def load_plot_batch_profile(path: str | Path | None = None) -> dict[str, Any]:
    """Load batch ids/paths from a profile JSON (example: examples/Y-7/plot_coverage.json)."""

    chosen = Path(path).expanduser() if path else None
    if chosen is None:
        env = str(os.environ.get("CDM_IR_PLOT_COVERAGE_CONFIG") or "").strip()
        chosen = Path(env).expanduser() if env else EXAMPLE_PLOT_PROFILE
    if not chosen.is_file():
        return {}
    try:
        payload = json.loads(chosen.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def resolve_plot_batch(
    *,
    projects: Sequence[str] | None = None,
    old_coverage: str | Path | None = None,
    v2_report: str | Path | None = None,
    skip_audit: str | Path | None = None,
    skip_audit_project: str | None = None,
    config_path: str | Path | None = None,
    outputs: Path | None = None,
) -> dict[str, Any]:
    """Resolve batch project ids from argv/env; example default is examples/Y-7 data."""

    profile = load_plot_batch_profile(config_path)
    env_projects = _split_ids(os.environ.get("CDM_IR_PLOT_PROJECTS") or "")
    names = tuple(projects) if projects else env_projects or tuple(
        str(item).strip() for item in (profile.get("projects") or ()) if str(item).strip()
    )
    if not names:
        raise ValueError(
            "plot-coverage batch needs project ids: --projects, "
            "CDM_IR_PLOT_PROJECTS, or CDM_IR_PLOT_COVERAGE_CONFIG "
            f"(example default {EXAMPLE_PLOT_PROFILE})"
        )
    root = outputs if outputs is not None else OUTPUTS
    old_raw = (
        old_coverage
        or os.environ.get("CDM_IR_PLOT_OLD_COVERAGE")
        or profile.get("old_coverage")
    )
    v2_raw = (
        v2_report
        or os.environ.get("CDM_IR_PLOT_V2_REPORT")
        or profile.get("v2_report")
        or (root / "underlay-data-coverage-v2.json")
    )
    skip_raw = (
        skip_audit
        or os.environ.get("CDM_IR_PLOT_SKIP_AUDIT")
        or profile.get("skip_audit")
    )
    skip_project = (
        str(skip_audit_project or "").strip()
        or str(os.environ.get("CDM_IR_PLOT_SKIP_AUDIT_PROJECT") or "").strip()
        or str(profile.get("skip_audit_project") or "").strip()
        or None
    )
    q6_raw = profile.get("q6_i_split")
    q6_map = dict(q6_raw) if isinstance(q6_raw, Mapping) else {}
    return {
        "projects": names,
        "old_coverage": _as_path(old_raw, base=COMPILER_ROOT) if old_raw else None,
        "v2_report": _as_path(v2_raw, base=COMPILER_ROOT),
        "skip_audit": _as_path(skip_raw, base=COMPILER_ROOT) if skip_raw else None,
        "skip_audit_project": skip_project,
        "q6_i_split": q6_map,
        "outputs": root,
    }


def build_v2_report(
    projects: Sequence[str] | None = None,
    *,
    old_coverage: str | Path | None = None,
    v2_path: str | Path | None = None,
    outputs: Path | None = None,
    q6_i_split: Mapping[str, Any] | None = None,
    config_path: str | Path | None = None,
) -> dict[str, Any]:
    batch = resolve_plot_batch(
        projects=projects,
        old_coverage=old_coverage,
        v2_report=v2_path,
        config_path=config_path,
        outputs=outputs,
    )
    names = batch["projects"]
    old_path: Path | None = batch["old_coverage"]
    report_path: Path = batch["v2_report"]
    q6_map = dict(q6_i_split) if q6_i_split is not None else dict(batch["q6_i_split"])
    root: Path = batch["outputs"]
    old = json.loads(old_path.read_text(encoding="utf-8")) if old_path and old_path.is_file() else {}
    old_projects = old.get("projects") or {}
    revisions = load_revisions(report_path)
    project_reports: dict[str, Any] = {}
    table: list[dict[str, Any]] = []
    for project in names:
        print(f"== {project}: classify + skip audit ==", flush=True)
        old_cov = (old_projects.get(project) or {}).get("A_object_coverage") or {}
        old_row = {
            "n_drawable_entities": old_cov.get("n_drawable_entities"),
            "n_painted": old_cov.get("n_painted"),
            "painted": old_cov.get("n_painted"),
            "pct_painted_over_drawable_entities": old_cov.get("pct_painted_over_drawable_entities"),
            "pct_painted_over_entities": old_cov.get("pct_painted_over_entities"),
        }
        q6 = q6_map.get(project)
        report = audit_project(
            project,
            raw_path=raw_path_for(project, outputs=root),
            packages_dir=root / project / "sheet-packages",
            old_row=old_row,
            q6_i_split=q6 if isinstance(q6, Mapping) else None,
        )
        attach_skip_sample(report, minimum=200 if project.endswith("architecture") else 50)
        project_reports[project] = report
        table.append(
            {
                "project": project,
                "n_objects": report["n_objects"],
                "n_entities": report["n_entities"],
                "n_plot_reachable": report["n_plot_reachable_entities"],
                "painted": report["painted"],
                "handled": report["handled"],
                "pct_painted_over_plot_reachable": report["pct_painted_over_plot_reachable"],
                "pct_handled_over_plot_reachable": report["pct_handled_over_plot_reachable"],
                "pct_painted_over_drawable_entities_raw": report["pct_painted_over_drawable_entities_raw"],
                "n_presenter_painted_all": report.get("n_presenter_painted_all"),
                "pct_on_sheet_intersect_over_reachable": (
                    (report.get("package_join") or {}).get(
                        "pct_on_sheet_intersect_over_reachable"
                    )
                ),
            }
        )
    combined = {
        "project": "combined_unique_raw_files",
        "n_objects": sum(item["n_objects"] for item in table),
        "n_entities": sum(item["n_entities"] for item in table),
        "n_plot_reachable": sum(item["n_plot_reachable"] for item in table),
        "painted": sum(item["painted"] for item in table),
        "handled": sum(item["handled"] for item in table),
    }
    combined["pct_painted_over_plot_reachable"] = pct(
        combined["painted"], combined["n_plot_reachable"]
    )
    combined["pct_handled_over_plot_reachable"] = pct(
        combined["handled"], combined["n_plot_reachable"]
    )
    old_combined = (old.get("combined_unique_raw_files") or {}).get("A_object_coverage") or {}
    combined["pct_painted_over_drawable_entities_raw"] = old_combined.get(
        "pct_painted_over_drawable_entities"
    )
    combined["n_presenter_painted_all"] = sum(
        int(item.get("n_presenter_painted_all") or 0) for item in table
    )
    table.append(combined)
    payload: dict[str, Any] = {
        "kind": "underlay-data-coverage-v2",
        "description": (
            "Underlay coverage with plot-reachable denominators. "
            "Library block defs and object machinery are excluded by INSERT-reference "
            "closure, never by name patterns. Previous raw-denominator file is unchanged."
        ),
        "previous": str(old_path) if old_path else None,
        "classifier": "cdm_ir.audit.plot_reachability",
        "denominators": {
            "n_objects": "len(raw OBJECTS)",
            "n_entities": "OBJECTS with LibreDWG key 'entity'",
            "n_plot_reachable_entities": (
                "entities in model/paper space or in a block reached by INSERT "
                "from a content-bearing space, including plot-suppressed ones. "
                "INSERT-owned ATTRIB inherit the INSERT's owner chain."
            ),
            "painted": (
                "unique plot-reachable handles for which sheet_underlay._paint_occurrence "
                "incremented a draw count (same path as the previous coverage file)"
            ),
            "handled": (
                "painted + INSERT placeholders with painted/packaged children + "
                "invisible / no-plot / frozen-off + outside-frame / empty / viewport"
            ),
            "pct_painted_over_drawable_entities_raw": (
                "previous headline from the prior raw-denominator coverage file "
                "(drawable-entity raw denominator, includes unused libraries)"
            ),
            "pct_on_sheet_intersect_over_reachable": (
                "unique sheet-package handle membership / plot-reachable entities; "
                "not raw-bbox-inside-frame"
            ),
        },
        "summary_table": table,
        "projects": project_reports,
    }
    if revisions:
        payload["revisions"] = revisions
    return payload


def as_plot_coverage_file(
    report: Mapping[str, Any],
    revisions: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    project = str(report["project"])
    payload: dict[str, Any] = {
        "kind": "plot-coverage",
        "description": PLOT_COVERAGE_DESCRIPTION,
        "project": project,
        "raw_path": report["raw_path"],
        "classifier": report["classifier"],
        "n_objects": report["n_objects"],
        "n_entities": report["n_entities"],
        "n_plot_reachable_entities": report["n_plot_reachable_entities"],
        "by_category": report["by_category"],
        "n_library_definition": report["n_library_definition"],
        "n_machinery": report["n_machinery"],
        "n_tables_referenced_by_reachable": report["n_tables_referenced_by_reachable"],
        "n_on_any_sheet_package": report["n_on_any_sheet_package"],
        "package_join": report.get("package_join"),
        "unused_inventory": report.get("unused_inventory"),
        "previews_manifest": str(OUTPUTS / project / "previews" / "manifest.json"),
        "painted": report["painted"],
        "handled": report["handled"],
        "pct_painted_over_plot_reachable": report["pct_painted_over_plot_reachable"],
        "parse_rate": report["pct_painted_over_plot_reachable"],
        "n_presenter_painted_all": report["n_presenter_painted_all"],
        "paint_source": report["paint_source"],
        "painted_subset_of_reachable": report.get("painted_subset_of_reachable"),
        "n_painted_minus_reachable": report.get("n_painted_minus_reachable"),
        "handled_skip_reasons": report["handled_skip_reasons"],
        "n_unpainted_reachable": report["n_unpainted_reachable"],
    }
    if revisions:
        payload["revisions"] = list(revisions)
    return payload


def main(argv: Sequence[str] | None = None) -> int:
    import argparse

    from cdm_ir.core.io import write_json

    parser = argparse.ArgumentParser(
        description="Batch plot-coverage for one or more compiled projects.",
    )
    parser.add_argument(
        "--projects",
        help="Colon/comma-separated project ids. Also reads CDM_IR_PLOT_PROJECTS.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        help="Batch profile JSON (example default: examples/Y-7/plot_coverage.json).",
    )
    parser.add_argument("--old-coverage", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--skip-audit", type=Path)
    parser.add_argument("--skip-audit-project")
    args = parser.parse_args(argv)
    batch = resolve_plot_batch(
        projects=_split_ids(args.projects) if args.projects else None,
        old_coverage=args.old_coverage,
        v2_report=args.output,
        skip_audit=args.skip_audit,
        skip_audit_project=args.skip_audit_project,
        config_path=args.config,
    )
    names = batch["projects"]
    root: Path = batch["outputs"]
    skip_out: Path | None = batch["skip_audit"]
    skip_project = batch["skip_audit_project"]
    coverage_revisions = {
        project: load_revisions(root / project / "audit" / "plot-coverage.json")
        for project in names
    }
    skip_revisions = load_revisions(skip_out) if skip_out else []
    report = build_v2_report(
        names,
        old_coverage=batch["old_coverage"],
        v2_path=batch["v2_report"],
        outputs=root,
        q6_i_split=batch["q6_i_split"],
        config_path=args.config,
    )
    out: Path = batch["v2_report"]
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for project in names:
        dest = root / project / "audit" / "plot-coverage.json"
        write_json(
            dest,
            as_plot_coverage_file(report["projects"][project], coverage_revisions[project]),
        )
        print(f"wrote {dest}", flush=True)
    if skip_out and skip_project and skip_project in report["projects"]:
        arch = report["projects"][skip_project]
        skip_payload: dict[str, Any] = {
            "kind": "plot-reachability-skip-audit",
            "project": skip_project,
            "n_plot_reachable_entities": arch["n_plot_reachable_entities"],
            "painted": arch["painted"],
            "handled": arch["handled"],
            **arch["skip_audit"],
            "n_unjustified": arch["n_unjustified"],
            "unjustified_dxf": arch["unjustified_dxf"],
            "unjustified_samples": arch["unjustified_samples"],
            "package_join": arch.get("package_join"),
            "unused_inventory": arch.get("unused_inventory"),
        }
        if skip_revisions:
            skip_payload["revisions"] = skip_revisions
        skip_out.parent.mkdir(parents=True, exist_ok=True)
        skip_out.write_text(
            json.dumps(skip_payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        print(f"wrote {skip_out}", flush=True)
    print(json.dumps(report["summary_table"], ensure_ascii=False, indent=2), flush=True)
    print(f"wrote {out}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
