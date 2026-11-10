"""PresenterView：提取器与底图共用的只读视口。"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections import defaultdict
from datetime import datetime, timezone, timedelta
from pathlib import Path
from types import MappingProxyType
from typing import Any, Iterable, Mapping, Sequence

from cdm_ir.audit.plot_reachability import classify_objects
from cdm_ir.core.facts import CadFacts, load_cad_facts
from cdm_ir.core.plot_visibility import is_closed_bulge_loop, is_plot_visible
from cdm_ir.core.revision import revision_key as make_revision_key
from cdm_ir.evidence.bulge_normalize import (
    closed_lwpolyline_circle,
    open_bulge_arcs,
)
from cdm_ir.evidence.linetype_resolve import (
    CENTERISH_METHOD,
    count_centerish_line_objects,
    raw_handle_key,
    resolved_linetype,
)
from cdm_ir.spatial.axis_geometry import apply_matrix, bbox as coerce_bbox, is_point
from cdm_ir.spatial.dimension_native import load_dimension_payloads

SCHEMA_ID = "cdm.presenter_view.entity/1.0.0"
SCHEMA_VERSION = "1.0.0"
MANIFEST_SCHEMA_ID = "cdm.artifact_manifest/1.0.0"
TZ_SHANGHAI = timezone(timedelta(hours=8))
TEXT_DXF = {"TEXT", "ATTRIB", "ATTDEF", "MTEXT"}
ATTRIB_DXF = {"ATTRIB", "ATTDEF"}
DIMENSION_PREFIX = "DIMENSION"
GRAPHIC_BY_DXF = {
    "LINE": "segment",
    "LWPOLYLINE": "polyline",
    "POLYLINE": "polyline",
    "ELLIPSE": "polyline",
    "SPLINE": "polyline",
    "CIRCLE": "circle",
    "ARC": "arc",
    "HATCH": "hatch",
    "SOLID": "hatch",
    "TEXT": "text",
    "MTEXT": "text",
    "ATTRIB": "text",
    "ATTDEF": "text",
    "INSERT": "insert",
    "POINT": "other",
}


class EntityRecord(Mapping[str, Any]):
    """只读实体记录。字段见契约 §2.4。"""

    __slots__ = ("_data",)

    def __init__(self, data: Mapping[str, Any]) -> None:
        self._data = MappingProxyType(dict(data))

    def __getitem__(self, key: str) -> Any:
        return self._data[key]

    def __iter__(self):
        return iter(self._data)

    def __len__(self) -> int:
        return len(self._data)

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        try:
            return self._data[name]
        except KeyError as error:
            raise AttributeError(name) from error

    def get(self, key: str, default: Any = None) -> Any:
        return self._data.get(key, default)

    def as_dict(self) -> dict[str, Any]:
        return dict(self._data)


class LtypeTables:
    def __init__(self, payload: Mapping[str, Any]) -> None:
        self._payload = payload
        layers = payload.get("layers") if isinstance(payload.get("layers"), Mapping) else {}
        ltypes = payload.get("ltypes") if isinstance(payload.get("ltypes"), Mapping) else {}
        self._layer_by_name = {
            str(item.get("name") or "").upper(): item
            for item in layers.values()
            if isinstance(item, Mapping) and item.get("name")
        }
        self._ltype_by_name = {
            str(item.get("name") or "").upper(): item
            for item in ltypes.values()
            if isinstance(item, Mapping) and item.get("name")
        }

    def layer(self, name: str) -> Mapping[str, Any] | None:
        return self._layer_by_name.get(str(name or "").upper())

    def ltype(self, name: str) -> Mapping[str, Any] | None:
        return self._ltype_by_name.get(str(name or "").upper())

    def as_dict(self) -> Mapping[str, Any]:
        return self._payload


class SheetPresenterView:
    def __init__(
        self,
        *,
        drawing_number: str,
        scale_denom: float | None,
        frame_bbox: tuple[float, float, float, float],
        view_bbox: tuple[float, float, float, float],
        artifact_fingerprint: str,
        records: Sequence[EntityRecord],
    ) -> None:
        self.drawing_number = drawing_number
        self.scale_denom = scale_denom
        self.frame_bbox = frame_bbox
        self.view_bbox = view_bbox
        self.artifact_fingerprint = artifact_fingerprint
        self._records = tuple(records)
        self._by_handle: dict[str, list[EntityRecord]] = defaultdict(list)
        self._by_source: dict[str, list[EntityRecord]] = defaultdict(list)
        self._by_occ: dict[str, EntityRecord] = {}
        self._by_dxf: dict[str, list[EntityRecord]] = defaultdict(list)
        for record in self._records:
            handle = str(record.get("handle") or "")
            if handle:
                self._by_handle[handle].append(record)
            source_id = str(record.get("source_record_id") or "")
            if source_id:
                self._by_source[source_id].append(record)
            occ = str(record.get("occurrence_id") or "")
            if occ and occ not in self._by_occ:
                self._by_occ[occ] = record
            dxf = str(record.get("dxf") or "")
            if dxf:
                self._by_dxf[dxf].append(record)

    def records(self) -> tuple[EntityRecord, ...]:
        return self._records

    def by_handle(self, handle: str) -> tuple[EntityRecord, ...]:
        return tuple(self._by_handle.get(raw_handle_key(handle) or str(handle).upper(), ()))

    def by_source_record_id(self, source_record_id: str) -> tuple[EntityRecord, ...]:
        return tuple(self._by_source.get(str(source_record_id), ()))

    def by_occurrence_id(self, occurrence_id: str) -> EntityRecord | None:
        return self._by_occ.get(str(occurrence_id))

    def by_dxf(self, *dxf: str) -> tuple[EntityRecord, ...]:
        wanted = {str(item).upper() for item in dxf}
        found: list[EntityRecord] = []
        for token in wanted:
            found.extend(self._by_dxf.get(token, ()))
        return tuple(found)

    def window(
        self,
        bbox: tuple[float, float, float, float] | None = None,
        *,
        plot_visible_only: bool = True,
        dxf: tuple[str, ...] = (),
    ) -> tuple[EntityRecord, ...]:
        box = bbox or self.view_bbox
        wanted_dxf = {str(item).upper() for item in dxf} if dxf else None
        found: list[EntityRecord] = []
        for record in self._records:
            if plot_visible_only and not record.get("plot_visible"):
                continue
            if wanted_dxf is not None and str(record.get("dxf") or "").upper() not in wanted_dxf:
                continue
            record_box = coerce_bbox(record.get("bbox"))
            if record_box is None or not _boxes_overlap(record_box, box):
                continue
            found.append(record)
        return tuple(found)

    def circles(self) -> tuple[EntityRecord, ...]:
        return tuple(item for item in self._records if item.get("graphic_kind") == "circle")

    def paths(self) -> tuple[EntityRecord, ...]:
        return tuple(item for item in self._records if item.get("graphic_kind") == "segment")

    def polylines(self) -> tuple[EntityRecord, ...]:
        return tuple(item for item in self._records if item.get("graphic_kind") == "polyline")

    def arcs(self) -> tuple[EntityRecord, ...]:
        native = [item for item in self._records if item.get("graphic_kind") == "arc"]
        extra: list[EntityRecord] = []
        for record in self._records:
            if record.get("graphic_kind") != "polyline":
                continue
            for index, arc in enumerate(record.get("bulge_arcs") or ()):
                payload = dict(record.as_dict())
                payload["graphic_kind"] = "arc"
                payload["geometry"] = {
                    "type": "Arc",
                    **arc,
                }
                payload["occurrence_id"] = f"{record.get('occurrence_id')}#bulge:{index}"
                extra.append(EntityRecord(payload))
        return tuple(native + extra)

    def texts(self) -> tuple[EntityRecord, ...]:
        return tuple(item for item in self._records if item.get("graphic_kind") == "text")

    def dimensions(self) -> tuple[EntityRecord, ...]:
        return tuple(item for item in self._records if item.get("graphic_kind") == "dimension")

    def inserts(self) -> tuple[EntityRecord, ...]:
        return tuple(
            item
            for item in self._records
            if item.get("graphic_kind") == "insert" or str(item.get("dxf") or "") == "INSERT"
        )


class PresenterView:
    def __init__(self, root: Path, manifest: Mapping[str, Any], tables: LtypeTables) -> None:
        self.root = Path(root)
        self.manifest = dict(manifest)
        self._tables = tables
        self._plot: dict[str, str] = {}
        plot_path = self.root / "plot_class.jsonl"
        if plot_path.is_file():
            with plot_path.open(encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    row = json.loads(line)
                    hid = str(row.get("handle") or "")
                    if hid:
                        self._plot[hid] = str(row.get("category") or "")
        self._sheets: dict[str, SheetPresenterView] = {}

    @classmethod
    def open(cls, destination: Path) -> PresenterView:
        root = Path(destination) / "presenter-view"
        if not root.is_dir():
            root = Path(destination)
        manifest_path = root / "manifest.json"
        if not manifest_path.is_file():
            raise FileNotFoundError(f"缺少 presenter-view manifest: {manifest_path}")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        tables_path = root / "tables.json"
        tables = LtypeTables(
            json.loads(tables_path.read_text(encoding="utf-8")) if tables_path.is_file() else {}
        )
        return cls(root, manifest, tables)

    def sheet(self, drawing_number: str) -> SheetPresenterView:
        token = str(drawing_number or "").strip().upper()
        cached = self._sheets.get(token)
        if cached is not None:
            return cached
        # 按页加载：清掉其它页，禁止整 DWG 常驻。
        self._sheets.clear()
        sheet_dir = self.root / "sheets" / token
        entities_path = sheet_dir / "entities.jsonl"
        index_path = sheet_dir / "index.json"
        if not entities_path.is_file():
            raise FileNotFoundError(f"缺少页实体: {entities_path}")
        index = json.loads(index_path.read_text(encoding="utf-8")) if index_path.is_file() else {}
        catalog = index.get("insert_catalog") if isinstance(index.get("insert_catalog"), Mapping) else {}
        records = []
        with entities_path.open(encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                row = json.loads(line)
                if str(row.get("dxf") or "") == "INSERT" or row.get("graphic_kind") == "insert":
                    from cdm_ir.evidence.insert_catalog import apply_insert_meta

                    meta = catalog.get(str(row.get("handle") or "").upper())
                    apply_insert_meta(row, meta if isinstance(meta, Mapping) else None)
                records.append(EntityRecord(row))
        frame = tuple(index.get("frame_bbox") or (0.0, 0.0, 0.0, 0.0))
        view = tuple(index.get("view_bbox") or frame)
        scale = index.get("scale_denom")
        view_sheet = SheetPresenterView(
            drawing_number=token,
            scale_denom=float(scale) if scale else None,
            frame_bbox=(float(frame[0]), float(frame[1]), float(frame[2]), float(frame[3])),
            view_bbox=(float(view[0]), float(view[1]), float(view[2]), float(view[3])),
            artifact_fingerprint=str(index.get("artifact_fingerprint") or ""),
            records=records,
        )
        self._sheets[token] = view_sheet
        return view_sheet

    def tables(self) -> LtypeTables:
        return self._tables

    def plot_class(self, handle: str) -> str:
        return self._plot.get(raw_handle_key(handle) or str(handle).upper(), "")


def build_project_view(
    destination: str | Path,
    *,
    cad_ir_root: str | Path | None = None,
    raw_path: str | Path | None = None,
    documents_dir: str | Path | None = None,
    source_dir: str | Path | None = None,
    sheet_packages_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Join raw+CAD-IR+切页名单，写出 presenter-view/。"""

    from cdm_ir.preview.cli import _cad_ir_root, _libredwg_raw_path
    from cdm_ir.preview.sheet_underlay import (
        SheetUnderlay,
        _drop_exploded_mtext_copies,
        _index_raw_tables,
        _index_tables,
        _lookup_raw,
        _merge_draw_data,
        _merge_source_with_raw,
        _paint_occurrence,
        decode_cad_text,
        header_ltscale,
        index_libredwg_raw,
        load_libredwg_document,
        load_sheet_package,
    )
    from cdm_ir.preview.style import PresenterStyle
    from cdm_ir.spatial.axis_geometry import bbox as axis_bbox

    dest = Path(destination).expanduser().resolve()
    packages_dir = Path(sheet_packages_dir) if sheet_packages_dir else dest / "sheet-packages"
    docs_dir = Path(documents_dir) if documents_dir else dest / "documents"
    src_dir = Path(source_dir) if source_dir else dest / "source"
    cad_ir = Path(cad_ir_root) if cad_ir_root else _cad_ir_root(dest)
    raw_file = Path(raw_path) if raw_path else _libredwg_raw_path(cad_ir)
    facts = load_cad_facts(cad_ir)
    raw_objects, header = load_libredwg_document(raw_file)
    ltscale = header_ltscale(header)
    rev = make_revision_key(src_dir, docs_dir, cad_ir)
    if not re.fullmatch(r"[0-9a-f]+", rev or ""):
        rev = _hash_paths([raw_file]).removeprefix("sha256:")[:16]
    attrib_owners = _attrib_owner_handles(raw_objects)
    from cdm_ir.evidence.insert_catalog import (
        apply_insert_meta,
        build_insert_catalog,
        catalog_subset_for_handles,
        write_project_insert_catalog,
    )

    insert_catalog = build_insert_catalog(raw_objects, facts)
    out_root = dest / "presenter-view"
    sheets_root = out_root / "sheets"
    sheets_root.mkdir(parents=True, exist_ok=True)

    layers, ltypes, styles, children = _index_tables(facts.objects)
    raw_by_ordinal, raw_by_handle = index_libredwg_raw(raw_objects)
    raw_layers, raw_ltypes, raw_styles = _index_raw_tables(raw_objects)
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
        "drawing_ltscale": float(ltscale) if ltscale else 1.0,
        "presenter": PresenterStyle(),
    }
    classified = classify_objects(raw_objects, facts.occurrences)
    plot_by_handle = {row.handle: row for row in classified if row.handle}
    dim_payloads: dict[str, dict[str, Any]] = {}
    records_path = src_dir / "source_records.jsonl"
    if records_path.is_file():
        dim_rows: list[dict[str, Any]] = []
        with records_path.open(encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                dim_rows.append(json.loads(line))
        dim_payloads = load_dimension_payloads(dim_rows)

    by_path = {
        str(item.get("occurrence_path") or ""): item
        for item in facts.occurrences
        if item.get("occurrence_path")
    }
    drawings = _list_drawings(packages_dir)
    sheet_summaries: list[dict[str, Any]] = []
    entity_hashes: list[tuple[str, str]] = []
    for drawing in drawings:
        package = load_sheet_package(packages_dir, drawing)
        frame = axis_bbox(package.get("frame_bbox"))
        if frame is None:
            raise ValueError(f"{drawing} 切页包没有 frame_bbox")
        scale_denom = _scale_denom(package)
        entities = list(package.get("entities") or ())
        selected: list[tuple[Mapping[str, Any], str, Mapping[str, Any]]] = []
        missing = 0
        for entity in entities:
            path = str(entity.get("instance_id") or "")
            occurrence = by_path.get(path)
            if occurrence is None:
                missing += 1
                continue
            selected.append((occurrence, str(entity.get("layer") or ""), entity))
        package_objects = {str(item.get("object") or "") for item, _hint, _ent in selected}
        underlay = _empty_underlay()
        records: list[dict[str, Any]] = []
        for occurrence, layer_hint, entity in selected:
            snap = _underlay_snap(underlay)
            _paint_occurrence(
                underlay,
                facts,
                occurrence,
                tables=tables,
                layer_hint=layer_hint,
                package_objects=package_objects,
            )
            draw_ops = _underlay_delta(underlay, snap)
            record = _build_record(
                facts,
                occurrence,
                entity,
                tables=tables,
                layer_hint=layer_hint,
                revision_key=rev,
                scale_denom=scale_denom,
                plot_by_handle=plot_by_handle,
                dim_payloads=dim_payloads,
                raw_by_handle=raw_by_handle,
                raw_by_ordinal=raw_by_ordinal,
                draw_ops=draw_ops,
                attrib_owners=attrib_owners,
                insert_catalog=insert_catalog,
            )
            records.append(record)
        _drop_exploded_mtext_copies(underlay)
        sheet_dir = sheets_root / drawing
        sheet_dir.mkdir(parents=True, exist_ok=True)
        entities_path = sheet_dir / "entities.jsonl"
        payload = "".join(_dump_jsonl_line(item) + "\n" for item in records)
        entities_path.write_text(payload, encoding="utf-8")
        digest = "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()
        entity_hashes.append((drawing, digest))
        insert_handles = [
            str(item.get("handle") or "")
            for item in records
            if str(item.get("dxf") or "") == "INSERT"
        ]
        index = {
            "drawing_number": drawing,
            "n_entities": len(records),
            "missing_occurrence": missing,
            "frame_bbox": list(frame),
            "view_bbox": list(frame),
            "scale_denom": scale_denom,
            "artifact_fingerprint": digest,
            "by_handle": _index_by_handle(records),
            "by_dxf": _index_by_dxf(records),
            "insert_catalog": catalog_subset_for_handles(insert_catalog, insert_handles),
        }
        (sheet_dir / "index.json").write_text(
            json.dumps(index, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        sheet_summaries.append(
            {
                "drawing_number": drawing,
                "n_entities": len(records),
                "artifact_fingerprint": digest,
            }
        )
        print(f"presenter-view {drawing} entities={len(records)}", flush=True)

    census = count_centerish_line_objects(facts.objects, raw_by_handle, tables)
    tables_payload = {
        "layers": _compact_table(layers, ("name", "linetype_ref", "handle", "source_id")),
        "ltypes": _compact_ltypes(ltypes, raw_ltypes),
        "styles": _compact_table(styles, ("name", "font_file", "handle", "source_id")),
        "drawing_ltscale": float(ltscale) if ltscale else 1.0,
        "linetype_census": census,
        "linetype_census_method": CENTERISH_METHOD,
    }
    (out_root / "tables.json").write_text(
        json.dumps(tables_payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    plot_lines = [
        _dump_jsonl_line(
            {
                "handle": row.handle,
                "category": row.category,
                "plot_reachable": row.plot_reachable,
                "plot_visible": row.category == "sheet_reachable",
                "dxf": row.dxf,
            }
        )
        for row in classified
        if row.handle
    ]
    (out_root / "plot_class.jsonl").write_text(
        "".join(line + "\n" for line in plot_lines), encoding="utf-8"
    )
    blob = "".join(drawing + "\n" + digest + "\n" for drawing, digest in entity_hashes)
    artifact_fp = "sha256:" + hashlib.sha256(blob.encode("utf-8")).hexdigest()
    consumed = {
        "cad_ir": _hash_paths(
            [
                cad_ir / "objects.jsonl",
                cad_ir / "occurrences.jsonl",
                cad_ir / "geometries.jsonl",
                cad_ir / "transforms.jsonl",
            ]
        ),
        "source_libredwg": _hash_paths([raw_file]),
        "sheet_packages": _hash_dir(packages_dir, suffix=".json"),
        "documents": _hash_dir(docs_dir, suffix=".jsonl") if docs_dir.is_dir() else "sha256:absent",
    }
    produced_at = datetime.now(TZ_SHANGHAI).replace(microsecond=0).isoformat()
    manifest = {
        "schema_id": MANIFEST_SCHEMA_ID,
        "schema_version": SCHEMA_VERSION,
        "extractor_id": "presenter_view",
        "schema_ids": [SCHEMA_ID],
        "produced_at": produced_at,
        "artifact_fingerprint": artifact_fp,
        "consumed_fingerprints": consumed,
        "cad_ir_fingerprint": consumed["cad_ir"],
        "raw_fingerprint": consumed["source_libredwg"],
        "sheet_packages_fingerprint": consumed["sheet_packages"],
        "role": "truth",
        "projects_from": None,
        "source_content_hash": None,
        "revision_key": rev,
        "sheets": sheet_summaries,
        "linetype_census": {
            "n_line": census["n_line"],
            "centerish": census["centerish"],
            "line_kind_center": census["line_kind_center"],
            "axis_layer_center_count": census["axis_layer_center_count"],
            "axis_layer_line_kind_center": census["axis_layer_line_kind_center"],
            "method": census["method"],
        },
        "emits_filename": "presenter-view/sheets/<D>/entities.jsonl",
    }
    write_project_insert_catalog(dest, insert_catalog)
    (out_root / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return manifest


def _build_record(
    facts: CadFacts,
    occurrence: Mapping[str, Any],
    entity: Mapping[str, Any],
    *,
    tables: Mapping[str, Any],
    layer_hint: str,
    revision_key: str,
    scale_denom: float | None,
    plot_by_handle: Mapping[str, Any],
    dim_payloads: Mapping[str, Mapping[str, Any]],
    raw_by_handle: Mapping[str, Mapping[str, Any]],
    raw_by_ordinal: Mapping[int, Mapping[str, Any]],
    draw_ops: list[dict[str, Any]],
    attrib_owners: Mapping[str, str],
    insert_catalog: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    from cdm_ir.preview.sheet_underlay import (
        _lookup_raw,
        _matrix_rotation_deg,
        _matrix_scale,
        _merge_draw_data,
        _merge_source_with_raw,
        _line_world,
        decode_cad_text,
    )

    source = facts.objects_by_ref.get(str(occurrence.get("object") or ""), {})
    raw = _lookup_raw(source, raw_by_handle, raw_by_ordinal) or {}
    source = _merge_source_with_raw(source, raw)
    dxf = str(source.get("dxf") or raw.get("entity") or raw.get("object") or entity.get("dxf") or "")
    handle = raw_handle_key(raw.get("handle") or source.get("handle") or entity.get("handle"))
    matrix = facts.transforms.get(str(occurrence.get("transform_ref") or ""))
    scale = _matrix_scale(matrix)
    rotation = _matrix_rotation_deg(matrix)
    geometry_blob = facts.geometries.get(str(source.get("geometry_ref") or ""), {})
    data = geometry_blob.get("data") if isinstance(geometry_blob, Mapping) else None
    data = data if isinstance(data, Mapping) else {}
    data = _merge_draw_data(data, raw)
    ltype = resolved_linetype(source, raw, tables)
    skip = None
    visible, reason = is_plot_visible(
        source,
        tables,
        raw=raw,
        layer_hint=layer_hint,
        allow_noplot_closed_bulge=is_closed_bulge_loop(dxf, data),
    )
    if not visible:
        skip = reason
    classified = plot_by_handle.get(handle)
    plot_category = str(getattr(classified, "category", "") or "")
    plot_reachable = bool(getattr(classified, "plot_reachable", False))
    path = str(occurrence.get("occurrence_path") or entity.get("instance_id") or "")
    occ_id = f"occurrence:{path}" if path else "occurrence:"
    nested = bool(entity.get("parent_instance_id")) or path.count("/") >= 2
    layer_name = str(
        source.get("layer_name")
        or entity.get("layer")
        or layer_hint
        or ""
    )
    graphic_kind, geometry, bulge_arcs = _record_geometry(
        dxf, data, matrix, scale, rotation, scale_denom
    )
    if dxf.startswith(DIMENSION_PREFIX):
        graphic_kind = "dimension"
    text_block = _text_block(dxf, source, data, matrix, scale, decode_cad_text)
    attrib_block = None
    if dxf in ATTRIB_DXF:
        owner_handle = raw_handle_key(
            raw.get("ownerhandle") or raw.get("owner") or source.get("owner_ref")
        )
        if not owner_handle:
            owner_handle = str(attrib_owners.get(handle) or "")
        parent = str(entity.get("parent_instance_id") or "")
        if not parent and "/" in path:
            parent = path.rsplit("/", 1)[0]
        attrib_block = {
            "owner_handle": owner_handle or None,
            "owner_occurrence_id": f"occurrence:{parent}" if parent else None,
            "attrib_invisible": _attrib_invisible_flag(raw, source),
        }
        graphic_kind = "text"
    dim_block = None
    if dxf.startswith(DIMENSION_PREFIX):
        payload = dim_payloads.get(handle) or {}
        dim_block = {
            "subtype": payload.get("subtype") or dxf.replace("DIMENSION_", "").lower() or "linear",
            "measurement": payload.get("measurement"),
            "dimension_text": payload.get("dimension_text") or "",
            "definition_points": payload.get("definition_points") or {},
        }
    occ_bbox = coerce_bbox(occurrence.get("bbox") or entity.get("bbox"))
    if occ_bbox is None:
        occ_bbox = _geometry_bbox(geometry)
    record = {
        "schema_id": SCHEMA_ID,
        "schema_version": SCHEMA_VERSION,
        "source_record_id": f"source-record:libredwg:{revision_key}:{handle}",
        "occurrence_id": occ_id,
        "handle": handle,
        "cad_object_ref": f"cad:{handle}" if handle else None,
        "dxf": dxf,
        "graphic_kind": graphic_kind,
        "layer_name": layer_name,
        "layer_leaf": layer_name.rsplit("$", 1)[-1] if layer_name else "",
        "linetype_resolved": ltype,
        "plot_visible": bool(visible),
        "plot_reachable": plot_reachable,
        "plot_skip_reason": skip,
        "plot_category": plot_category,
        "nested": nested,
        "transform_ref": occurrence.get("transform_ref"),
        "bbox": list(occ_bbox) if occ_bbox else None,
        "geometry": geometry,
        "text": text_block,
        "dimension": dim_block,
        "attrib": attrib_block,
        "draw_ops": draw_ops,
    }
    if bulge_arcs:
        record["bulge_arcs"] = bulge_arcs
    if graphic_kind == "insert" or dxf == "INSERT":
        from cdm_ir.evidence.insert_catalog import apply_insert_meta, insert_meta_for_handle

        apply_insert_meta(record, insert_meta_for_handle(insert_catalog or {}, handle))
    if graphic_kind == "circle" and geometry and scale_denom:
        radius = float(geometry.get("radius") or 0.0)
        if radius > 0:
            geometry["paper_diameter_mm"] = 2.0 * radius / scale_denom
    return record


def _record_geometry(
    dxf: str,
    data: Mapping[str, Any],
    matrix: Any,
    scale: float,
    rotation: float,
    scale_denom: float | None,
) -> tuple[str, dict[str, Any] | None, list[dict[str, Any]]]:
    from cdm_ir.preview.sheet_underlay import _coerce_draw_value, _line_world

    if dxf == "LINE":
        endpoints = _line_world(data, matrix)
        if endpoints is None:
            return "segment", None, []
        return (
            "segment",
            {
                "type": "Segment",
                "start": [endpoints[0][0], endpoints[0][1]],
                "end": [endpoints[1][0], endpoints[1][1]],
            },
            [],
        )
    if dxf == "CIRCLE":
        center = _coerce_draw_value(data.get("center"))
        if not is_point(center) or data.get("radius") is None:
            return "circle", None, []
        world = apply_matrix(center, matrix)
        radius = float(data["radius"]) * scale
        geom = {"type": "Circle", "center": [world[0], world[1]], "radius": radius}
        return "circle", geom, []
    if dxf == "ARC":
        center = _coerce_draw_value(data.get("center"))
        if not is_point(center) or data.get("radius") is None:
            return "arc", None, []
        world = apply_matrix(center, matrix)
        radius = float(data["radius"]) * scale
        start = math.degrees(float(data.get("start_angle") or 0.0)) + rotation
        end = math.degrees(float(data.get("end_angle") or 0.0)) + rotation
        return (
            "arc",
            {
                "type": "Arc",
                "center": [world[0], world[1]],
                "radius": radius,
                "start_angle_deg": start,
                "end_angle_deg": end,
            },
            [],
        )
    if dxf in {"LWPOLYLINE", "POLYLINE"}:
        circle = closed_lwpolyline_circle(data, matrix, apply_matrix=apply_matrix)
        if circle is not None:
            return (
                "circle",
                {
                    "type": "Circle",
                    "center": [circle["center"][0], circle["center"][1]],
                    "radius": float(circle["radius"]),
                },
                [],
            )
        arcs = []
        for item in open_bulge_arcs(data, matrix, apply_matrix=apply_matrix):
            arcs.append(
                {
                    "center": [item["center"][0], item["center"][1]],
                    "radius": item["radius"],
                    "start_angle_deg": item.get("start_angle_deg"),
                    "end_angle_deg": item.get("end_angle_deg"),
                    "start": [item["start"][0], item["start"][1]],
                    "end": [item["end"][0], item["end"][1]],
                }
            )
        from cdm_ir.preview.sheet_underlay import _polyline_nodes

        points = []
        bulges = []
        for point, bulge in _polyline_nodes(data):
            coerced = _coerce_draw_value(point)
            if not is_point(coerced):
                continue
            mapped = apply_matrix(coerced, matrix)
            points.append([mapped[0], mapped[1]])
            bulges.append(float(bulge or 0.0))
        return (
            "polyline",
            {
                "type": "Polyline",
                "points": points,
                "closed": bool(data.get("closed")),
                "bulges": bulges,
            },
            arcs,
        )
    if dxf.startswith(DIMENSION_PREFIX):
        return "dimension", None, []
    if dxf in TEXT_DXF:
        return "text", None, []
    if dxf == "INSERT":
        return "insert", None, []
    if dxf in {"HATCH", "SOLID"}:
        return "hatch", None, []
    kind = GRAPHIC_BY_DXF.get(dxf, "other")
    return kind, None, []


def _text_block(
    dxf: str,
    source: Mapping[str, Any],
    data: Mapping[str, Any],
    matrix: Any,
    scale: float,
    decode_cad_text,
) -> dict[str, Any] | None:
    if dxf not in TEXT_DXF:
        return None
    attrs = source.get("attributes") if isinstance(source.get("attributes"), Mapping) else {}
    raw_text = str(
        source.get("text")
        or source.get("text_value")
        or attrs.get("text_value")
        or data.get("text_value")
        or data.get("text")
        or ""
    )
    content = decode_cad_text(raw_text)
    insertion = data.get("ins_pt") or data.get("alignment_pt") or data.get("point") or data.get("insertion")
    from cdm_ir.preview.sheet_underlay import _coerce_draw_value

    point = _coerce_draw_value(insertion)
    if is_point(point):
        world = apply_matrix(point, matrix)
        insertion_xy = [world[0], world[1]]
    else:
        insertion_xy = None
    height = data.get("height") or data.get("text_height") or attrs.get("height") or source.get("height")
    try:
        height_value = float(height) * scale if height is not None else None
    except (TypeError, ValueError):
        height_value = None
    from cdm_ir.preview.sheet_underlay import _matrix_rotation_deg

    try:
        rotation_deg = float(data.get("rotation") or attrs.get("rotation") or 0.0)
    except (TypeError, ValueError):
        rotation_deg = 0.0
    rotation_deg = rotation_deg + _matrix_rotation_deg(matrix)
    return {
        "content": content,
        "insertion": insertion_xy,
        "height": height_value,
        "rotation_deg": rotation_deg,
        "style_ref": source.get("text_style_ref") or source.get("style_ref"),
        "bbox": None,
        "layer_name": source.get("layer_name"),
        "dxf": dxf,
    }


def apply_draw_ops(
    underlay: Any,
    ops: Sequence[Mapping[str, Any]],
    *,
    entity_ref: str = "",
) -> None:
    from cdm_ir.preview.sheet_underlay import INK, is_point_marker_disk

    for op in ops:
        kind = op.get("op")
        ref = str(op.get("ref") or entity_ref or "")
        if kind == "line":
            segment = _as_segment(op.get("segment"))
            underlay.lines.append((segment, INK, float(op.get("width") or 0.35), "solid"))
            underlay.line_refs.append(ref)
        elif kind == "polyline":
            points = [tuple(item) for item in op.get("points") or ()]
            underlay.polylines.append((points, INK, float(op.get("width") or 0.35), "solid"))
            underlay.polyline_refs.append(ref)
        elif kind == "circle":
            center = tuple(op.get("center") or (0.0, 0.0))
            underlay.circles.append(
                (center, float(op.get("radius") or 0.0), INK, float(op.get("width") or 0.35))
            )
            underlay.circle_refs.append(ref)
        elif kind == "disk":
            alpha = float(op.get("alpha") or 0.0)
            if is_point_marker_disk(alpha):
                underlay.skipped["point"] = underlay.skipped.get("point", 0) + 1
                continue
            center = tuple(op.get("center") or (0.0, 0.0))
            underlay.disks.append(
                (center, float(op.get("radius") or 0.0), INK, alpha)
            )
            underlay.disk_refs.append(ref)
        elif kind == "arc":
            center = tuple(op.get("center") or (0.0, 0.0))
            underlay.arcs.append(
                (
                    center,
                    float(op.get("radius") or 0.0),
                    float(op.get("start") or 0.0),
                    float(op.get("end") or 0.0),
                    INK,
                    float(op.get("width") or 0.35),
                )
            )
            underlay.arc_refs.append(ref)
        elif kind == "fill":
            points = [tuple(item) for item in op.get("points") or ()]
            underlay.fills.append((points, INK))
            underlay.fill_refs.append(ref)
        elif kind == "pattern_line":
            segment = _as_segment(op.get("segment"))
            underlay.pattern_lines.append((segment, INK, float(op.get("width") or 0.35)))
            underlay.pattern_refs.append(ref)
        elif kind == "label":
            label = dict(op.get("label") or {})
            origin = label.get("origin")
            if isinstance(origin, Sequence) and len(origin) >= 2:
                label["origin"] = (float(origin[0]), float(origin[1]))
            if ref and not label.get("handle"):
                label["handle"] = ref
            underlay.labels.append(label)
        elif kind == "label_key":
            key = op.get("label_key")
            if key:
                underlay.label_keys.add(_tupleize(key))
        elif kind == "skip":
            reason = str(op.get("reason") or "empty")
            underlay.skipped[reason] = underlay.skipped.get(reason, 0) + int(op.get("n") or 1)
        elif kind == "count":
            key = str(op.get("key") or "")
            if key:
                underlay.counts[key] = underlay.counts.get(key, 0) + int(op.get("n") or 1)


def collect_underlay_from_records(
    records: Sequence[Mapping[str, Any]],
    *,
    style: Any = None,
) -> Any:
    from cdm_ir.preview.sheet_underlay import _drop_exploded_mtext_copies

    underlay = _empty_underlay()
    for record in records:
        ops = record.get("draw_ops") or ()
        entity_ref = str(record.get("handle") or record.get("source_record_id") or "")
        apply_draw_ops(underlay, ops, entity_ref=entity_ref)
    _drop_exploded_mtext_copies(underlay)
    return underlay


def _empty_underlay():
    from cdm_ir.preview.sheet_underlay import SheetUnderlay

    return SheetUnderlay(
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


def _underlay_snap(underlay: Any) -> dict[str, Any]:
    return {
        "lines": len(underlay.lines),
        "polylines": len(underlay.polylines),
        "circles": len(underlay.circles),
        "disks": len(underlay.disks),
        "arcs": len(underlay.arcs),
        "fills": len(underlay.fills),
        "pattern_lines": len(underlay.pattern_lines),
        "labels": len(underlay.labels),
        "label_keys": set(underlay.label_keys),
        "skipped": dict(underlay.skipped),
        "counts": dict(underlay.counts),
    }


def _underlay_delta(underlay: Any, snap: Mapping[str, Any]) -> list[dict[str, Any]]:
    ops: list[dict[str, Any]] = []

    def _tail_refs(attr: str, ref_attr: str) -> list[str]:
        items = getattr(underlay, attr)
        refs = getattr(underlay, ref_attr, ())
        start = snap[attr]
        tail = items[start:]
        if len(refs) == len(items):
            return [str(item or "") for item in refs[start:]]
        return [""] * len(tail)

    def _with_ref(payload: dict[str, Any], ref: str) -> dict[str, Any]:
        if ref:
            payload["ref"] = ref
        return payload

    for item, ref in zip(underlay.lines[snap["lines"] :], _tail_refs("lines", "line_refs")):
        segment, _color, width, _style = item
        ops.append(_with_ref({"op": "line", "segment": _jsonable(segment), "width": width}, ref))
    for item, ref in zip(
        underlay.polylines[snap["polylines"] :], _tail_refs("polylines", "polyline_refs")
    ):
        points, _color, width, _style = item
        ops.append(_with_ref({"op": "polyline", "points": _jsonable(points), "width": width}, ref))
    for item, ref in zip(underlay.circles[snap["circles"] :], _tail_refs("circles", "circle_refs")):
        center, radius, _color, width = item
        ops.append(
            _with_ref(
                {"op": "circle", "center": _jsonable(center), "radius": radius, "width": width},
                ref,
            )
        )
    for item, ref in zip(underlay.disks[snap["disks"] :], _tail_refs("disks", "disk_refs")):
        center, radius, _color, alpha = item
        ops.append(
            _with_ref(
                {"op": "disk", "center": _jsonable(center), "radius": radius, "alpha": alpha},
                ref,
            )
        )
    for item, ref in zip(underlay.arcs[snap["arcs"] :], _tail_refs("arcs", "arc_refs")):
        center, radius, start, end, _color, width = item
        ops.append(
            _with_ref(
                {
                    "op": "arc",
                    "center": _jsonable(center),
                    "radius": radius,
                    "start": start,
                    "end": end,
                    "width": width,
                },
                ref,
            )
        )
    for item, ref in zip(underlay.fills[snap["fills"] :], _tail_refs("fills", "fill_refs")):
        points, _color = item
        ops.append(_with_ref({"op": "fill", "points": _jsonable(points)}, ref))
    for item, ref in zip(
        underlay.pattern_lines[snap["pattern_lines"] :],
        _tail_refs("pattern_lines", "pattern_refs"),
    ):
        segment, _color, width = item
        ops.append(_with_ref({"op": "pattern_line", "segment": _jsonable(segment), "width": width}, ref))
    old_keys = snap["label_keys"]
    for item in underlay.labels[snap["labels"] :]:
        ops.append({"op": "label", "label": _jsonable(item)})
    for key in sorted(underlay.label_keys - old_keys, key=repr):
        ops.append({"op": "label_key", "label_key": _jsonable(key)})
    for reason, value in underlay.skipped.items():
        diff = int(value) - int(snap["skipped"].get(reason, 0))
        if diff:
            ops.append({"op": "skip", "reason": reason, "n": diff})
    for key, value in underlay.counts.items():
        diff = int(value) - int(snap["counts"].get(key, 0))
        if diff:
            ops.append({"op": "count", "key": key, "n": diff})
    return ops


def _jsonable(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_jsonable(item) for item in value]
    if isinstance(value, list):
        return [_jsonable(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _tupleize(value: Any) -> tuple[Any, ...]:
    if isinstance(value, list):
        return tuple(_tupleize(item) if isinstance(item, list) else item for item in value)
    if isinstance(value, tuple):
        return tuple(_tupleize(item) if isinstance(item, (list, tuple)) else item for item in value)
    return value


def _as_segment(value: Any) -> tuple[tuple[float, float], tuple[float, float]]:
    start, end = value
    return (float(start[0]), float(start[1])), (float(end[0]), float(end[1]))


def _dump_jsonl_line(row: Mapping[str, Any]) -> str:
    return json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _list_drawings(packages_dir: Path) -> list[str]:
    return [
        path.stem.removeprefix("sheet-package-")
        for path in sorted(packages_dir.glob("sheet-package-*.json"))
        if path.stem.removeprefix("sheet-package-")
    ]


def _scale_denom(package: Mapping[str, Any]) -> float | None:
    value = package.get("scale_factor")
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _index_by_handle(records: Sequence[Mapping[str, Any]]) -> dict[str, list[int]]:
    index: dict[str, list[int]] = defaultdict(list)
    for offset, row in enumerate(records):
        handle = str(row.get("handle") or "")
        if handle:
            index[handle].append(offset)
    return dict(index)


def _index_by_dxf(records: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = defaultdict(int)
    for row in records:
        counts[str(row.get("dxf") or "")] += 1
    return dict(counts)


def _compact_table(
    table: Mapping[str, Mapping[str, Any]], keys: Sequence[str]
) -> dict[str, dict[str, Any]]:
    compact: dict[str, dict[str, Any]] = {}
    for key, item in table.items():
        if not isinstance(item, Mapping):
            continue
        attrs = item.get("attributes") if isinstance(item.get("attributes"), Mapping) else {}
        row = {}
        for field in keys:
            value = item.get(field)
            if value is None:
                value = attrs.get(field)
            if value is not None:
                row[field] = value
        compact[str(key)] = row
    return compact


def _compact_ltypes(
    cad_ir: Mapping[str, Mapping[str, Any]],
    raw: Mapping[str, Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    from cdm_ir.preview.dashes import cad_dash_lengths

    merged: dict[str, dict[str, Any]] = {}
    for key, item in {**dict(raw), **dict(cad_ir)}.items():
        if not isinstance(item, Mapping):
            continue
        attrs = item.get("attributes") if isinstance(item.get("attributes"), Mapping) else {}
        name = item.get("name") or attrs.get("name")
        dashes = item.get("dashes") or attrs.get("dashes")
        merged[str(key)] = {
            "name": name,
            "dashes": cad_dash_lengths(dashes),
        }
    return merged


def _hash_paths(paths: Sequence[Path]) -> str:
    digest = hashlib.sha256()
    for path in paths:
        digest.update(path.name.encode("utf-8"))
        digest.update(b"\0")
        if not path.is_file():
            digest.update(b"absent")
            continue
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
        digest.update(b"\0")
    return "sha256:" + digest.hexdigest()


def _hash_dir(root: Path, *, suffix: str) -> str:
    digest = hashlib.sha256()
    if not root.is_dir():
        return "sha256:absent"
    files = sorted(path for path in root.rglob("*") if path.is_file() and path.suffix == suffix)
    for path in files:
        digest.update(str(path.relative_to(root)).encode("utf-8"))
        digest.update(b"\0")
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
        digest.update(b"\0")
    return "sha256:" + digest.hexdigest()


def _boxes_overlap(
    inner: tuple[float, float, float, float],
    outer: tuple[float, float, float, float],
) -> bool:
    return not (inner[2] < outer[0] or inner[0] > outer[2] or inner[3] < outer[1] or inner[1] > outer[3])


def _geometry_bbox(geometry: Mapping[str, Any] | None) -> tuple[float, float, float, float] | None:
    if not isinstance(geometry, Mapping):
        return None
    if geometry.get("type") == "Circle":
        center = geometry.get("center") or ()
        radius = float(geometry.get("radius") or 0.0)
        if len(center) < 2 or radius <= 0:
            return None
        return (
            float(center[0]) - radius,
            float(center[1]) - radius,
            float(center[0]) + radius,
            float(center[1]) + radius,
        )
    if geometry.get("type") == "Segment":
        start, end = geometry.get("start") or (), geometry.get("end") or ()
        if len(start) < 2 or len(end) < 2:
            return None
        return (
            min(float(start[0]), float(end[0])),
            min(float(start[1]), float(end[1])),
            max(float(start[0]), float(end[0])),
            max(float(start[1]), float(end[1])),
        )
    points = geometry.get("points") or ()
    xs = [float(item[0]) for item in points if isinstance(item, Sequence) and len(item) >= 2]
    ys = [float(item[1]) for item in points if isinstance(item, Sequence) and len(item) >= 2]
    if not xs:
        return None
    return (min(xs), min(ys), max(xs), max(ys))


def _attrib_invisible_flag(raw: Mapping[str, Any], source: Mapping[str, Any]) -> bool:
    """ATTRIB 隐藏位：与 plot_reachability._entity_invisible 同口径。"""

    attrs = source.get("attributes") if isinstance(source.get("attributes"), Mapping) else {}
    for payload in (raw, source, attrs):
        if not isinstance(payload, Mapping):
            continue
        invisible = payload.get("invisible")
        try:
            if invisible is not None and int(invisible) & 1:
                return True
        except (TypeError, ValueError):
            pass
        flags = payload.get("flags")
        try:
            if flags is not None and int(flags) & 1:
                return True
        except (TypeError, ValueError):
            pass
    return False


def _attrib_owner_handles(raw_objects: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    """INSERT attribs / attrib_handles / first_attrib..last_attrib + ownerhandle。"""

    owners: dict[str, str] = {}
    for record in raw_objects:
        dxf = str(record.get("entity") or record.get("object") or "")
        handle = raw_handle_key(record.get("handle"))
        if dxf in ATTRIB_DXF and handle:
            owner = raw_handle_key(record.get("ownerhandle") or record.get("owner"))
            if owner:
                owners.setdefault(handle, owner)
            continue
        if dxf != "INSERT" or not handle:
            continue
        for key in ("attribs", "attrib_handles", "first_attrib", "last_attrib"):
            if key not in record:
                continue
            for child in _iter_handle_values(record.get(key)):
                owners.setdefault(child, handle)
    return owners


def _iter_handle_values(value: Any) -> list[str]:
    found: list[str] = []
    if value is None or isinstance(value, bool):
        return found
    if isinstance(value, Mapping):
        handle = raw_handle_key(value.get("handle") if "handle" in value else value)
        if handle:
            found.append(handle)
        return found
    if isinstance(value, (list, tuple)):
        for item in value:
            found.extend(_iter_handle_values(item))
        return found
    handle = raw_handle_key(value)
    if handle:
        found.append(handle)
    return found
