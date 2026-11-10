"""页角图例：样品命名 + 规定排布配对，平面重复确认。

宪法：页角样品命名，平面重复确认。特征只描述图形差。
禁止就近文字 / 就近对象，禁止图层名 / 颜色当规则。
legend_sample_to_plan 装配边留给战役六，本波只出样品端产物。
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Mapping, Sequence

from cdm_ir.evidence.compat import (
    consumed_presenter_fingerprint,
    sheet_drawings,
    texts_from_sheet,
    try_open_presenter,
    write_artifact_manifest,
)
from cdm_ir.observations.block_identity import (
    in_any_seat,
    is_legend_title,
    is_naming_text,
    item_bbox,
    item_center,
    point_in_box,
)
from cdm_ir.observations.symbol_variants import sheet_corner_windows
from cdm_ir.spatial.annotation_extractor import is_legend_sample_name

SCHEMA_ID = "cdm.legend/1.0.0"
SAMPLE_SCHEMA = "cdm.legend_sample/1.0.0"
SCHEMA_VERSION = "1.0.0"
RULE_ID = "legend_variants"
FORBIDDEN_BASIS = frozenset({"nearest_text", "nearest_object", "layer_name", "color"})
HOST_KINDS = frozenset({"insert", "hatch", "circle"})
ANON_BLOCK = frozenset({"*U", "", "?"})
SCHEDULE_MARKERS = ("柱名", "标高", "箍筋类型号")
TITLE_BLOCK_MARKERS = ("Designer", "Scale", "Drawing No.", "Discipline")
CLUSTER_TOL = 80.0
MIN_PLAN_REPEAT = 2

MANIFEST = {
    "id": "legend",
    "title": "图例提取器",
    "discipline": "common",
    "grammar_layer": "gb_linework",
    "depends_on": ("presenter_view", "annotation_extractor", "region_extractor"),
    "consumes": ("presenter_view", "annotation_extractor", "sheet_regions"),
    "emits": ("legend",),
    "code_paths": ("cdm_ir/extractors/common/legend.py",),
    "overlay": None,
    "in_default_pipeline": False,
    "frozen_if_discipline": (),
    "status": "embedded",
    "entry": "run_project_legend",
    "description": (
        "页角样品命名，平面重复确认。特征只描述图形差。"
        "legend_sample_to_plan 装配边留战役六；block_census 仍 --only。"
    ),
}


def collect_legend(destination: str | Path) -> dict[str, Any]:
    root = Path(destination).expanduser().resolve()
    presenter = try_open_presenter(root)
    if presenter is None:
        raise FileNotFoundError(f"缺少 presenter-view: {root}")
    revision = _revision_key(root)
    others = _load_annotation_others(root)
    seats: list[dict[str, Any]] = []
    samples: list[dict[str, Any]] = []
    sorted_keys: set[str] = set()
    for drawing in sheet_drawings(presenter):
        sheet = presenter.sheet(drawing)
        texts = texts_from_sheet(sheet)
        view_bbox = list(sheet.view_bbox)
        sheet_seats = _seats_for_sheet(texts, view_bbox)
        hosts = _hosts_from_sheet(sheet, sheet_seats, inside=True)
        plan_hosts = _hosts_from_sheet(sheet, sheet_seats, inside=False)
        for index, box in enumerate(sheet_seats):
            seats.append(_seat_record(drawing, box, texts, revision, index))
        if not sheet_seats:
            continue
        namings = _naming_texts(texts, sheet_seats)
        paired_keys: set[str] = set()
        for text, host in _pair_row_unique(namings, hosts):
            sample = _sample_from_pair(
                drawing, text, host, plan_hosts, revision, len(samples)
            )
            samples.append(sample)
            paired_keys.add(_text_key(text))
        for item in others:
            if str(item.get("drawing_number") or "") != drawing:
                continue
            key = _other_key(item)
            if key in sorted_keys:
                continue
            if not _other_is_sample(item, sheet_seats):
                continue
            if _text_key(item) in paired_keys:
                sorted_keys.add(key)
                continue
            samples.append(
                _sample_from_other(drawing, item, revision, len(samples))
            )
            sorted_keys.add(key)
    leftover = [item for item in others if _other_key(item) not in sorted_keys]
    if len(sorted_keys) + len(leftover) != len(others):
        raise RuntimeError("legend 结构 other 守恒失败")
    samples.sort(
        key=lambda item: (
            str(item.get("drawing_number") or ""),
            str(item.get("name") or ""),
            str(item.get("source_record_id") or ""),
        )
    )
    for index, item in enumerate(samples):
        item["sample_id"] = f"legend-sample:{revision}:{index:04d}"
    named_paired = sum(
        1 for item in samples if item.get("status") in {"named_paired", "plan_confirmed"}
    )
    plan_confirmed = sum(1 for item in samples if item.get("status") == "plan_confirmed")
    resolved_blocks = sum(
        1
        for item in samples
        if item.get("status") == "plan_confirmed"
        and str((item.get("graphic") or {}).get("block_name") or "")
        and str((item.get("graphic") or {}).get("block_name") or "") not in ANON_BLOCK
    )
    evidence = _merge_refs(
        [item.get("evidence_refs") or () for item in seats[:8]]
        + [item.get("evidence_refs") or () for item in samples[:8]]
    )
    source = next(
        (item for item in evidence if str(item).startswith("source-record:libredwg:")),
        f"source-record:libredwg:{revision}:{_token_handle('legend')}",
    )
    return {
        "schema_id": SCHEMA_ID,
        "schema_version": SCHEMA_VERSION,
        "source_record_id": source,
        "occurrence_id": "occurrence:legend",
        "object_type": "Legend",
        "status": "resolved" if samples or seats else "empty",
        "rule_id": RULE_ID,
        "seats": seats,
        "samples": samples,
        "counts": {
            "seats": len(seats),
            "samples": len(samples),
            "named_paired": named_paired,
            "named_unpaired": sum(
                1 for item in samples if item.get("status") == "named_unpaired"
            ),
            "plan_confirmed": plan_confirmed,
            "resolved_blocks": resolved_blocks,
            "other_total": len(others),
            "other_sorted": len(sorted_keys),
            "other_leftover": len(leftover),
        },
        "deferred": {
            "legend_sample_to_plan": "campaign_6",
            "block_census": "--only",
        },
        "evidence_refs": evidence,
    }


def run_project_legend(destination: str | Path) -> dict[str, Any]:
    root = Path(destination).expanduser().resolve()
    payload = collect_legend(root)
    folder = root / "components" / "legend"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "observations.json"
    path.write_text(_dump(payload), encoding="utf-8")
    write_artifact_manifest(
        folder / "manifest.json",
        extractor_id="legend",
        schema_ids=[SCHEMA_ID, SAMPLE_SCHEMA],
        artifact_path=path,
        consumed=consumed_presenter_fingerprint(root),
        extra={
            "id": "legend",
            "status": payload.get("status"),
            "record_count": (payload.get("counts") or {}).get("samples"),
            "seat_count": (payload.get("counts") or {}).get("seats"),
            "plan_confirmed": (payload.get("counts") or {}).get("plan_confirmed"),
            "plan_repeat_confirmation": "this_wave",
            "legend_sample_to_plan": "deferred_campaign_6",
            "block_census": "only",
        },
        role="truth",
    )
    return {
        "id": "legend",
        "status": payload.get("status"),
        "record_count": (payload.get("counts") or {}).get("samples"),
        "seat_count": (payload.get("counts") or {}).get("seats"),
        "source": str(path),
    }


def title_seat_box(box: Sequence[float]) -> tuple[float, float, float, float]:
    """「图例」标题展开成样品座。样品在标题下，不是就近搜索窗。"""

    width = max(float(box[2]) - float(box[0]), 1.0)
    height = max(float(box[3]) - float(box[1]), 1.0)
    return (
        float(box[0]) - min(max(width * 2.0, 400.0), 4000.0),
        float(box[1]) - min(max(height * 22.0, 2500.0), 12000.0),
        float(box[2]) + min(max(width * 8.0, 2500.0), 8000.0),
        float(box[3]) + min(max(height * 1.5, 200.0), 600.0),
    )


def paper_title_seat(box: Sequence[float]) -> tuple[float, float, float, float]:
    """纸面毫米：按标题框比例展开，不用世界坐标门槛。"""

    width = max(float(box[2]) - float(box[0]), 1.0)
    height = max(float(box[3]) - float(box[1]), 1.0)
    return (
        float(box[0]) - width * 2.0,
        float(box[1]) - height * 22.0,
        float(box[2]) + width * 8.0,
        float(box[3]) + height * 1.5,
    )


def row_left_band(box: Sequence[float]) -> tuple[float, float, float, float]:
    """样品在命名文字左侧同一行。不是就近窗。"""

    x0, y0, x1, y1 = (float(box[0]), float(box[1]), float(box[2]), float(box[3]))
    height = max(y1 - y0, 1.0)
    width = max(x1 - x0, 1.0)
    reach = min(3500.0, max(400.0, 8.0 * height, 2.5 * width))
    pad_y = height * 0.6
    return (x0 - reach, y0 - pad_y, x0, y1 + pad_y)


def feature_tags(host: Mapping[str, Any]) -> tuple[str, ...]:
    """只描述图形差：线型 / 涂黑 / 符号。"""

    tags: set[str] = set()
    kind = str(host.get("graphic_kind") or "").lower()
    dxf = str(host.get("dxf") or "").upper()
    if kind == "circle" or dxf == "CIRCLE":
        tags.add("shape:circle")
    elif kind == "hatch" or dxf in {"HATCH", "SOLID"}:
        tags.add("fill:solid" if dxf == "SOLID" or _is_solid_hatch(host) else "fill:hatch")
    elif kind == "insert" or dxf == "INSERT":
        tags.add("shape:insert")
    line_kind = _line_kind(host)
    if line_kind:
        tags.add(f"line:{line_kind}")
    return tuple(sorted(tags))


def _seats_for_sheet(
    texts: Sequence[Mapping[str, Any]],
    view_bbox: Sequence[float],
) -> list[tuple[float, float, float, float]]:
    seats = _title_seats(texts)
    if seats:
        return seats
    corner = _structure_corner_seat(view_bbox, texts)
    return [corner] if corner is not None else []


def _title_seats(
    texts: Sequence[Mapping[str, Any]],
) -> list[tuple[float, float, float, float]]:
    seats: list[tuple[float, float, float, float]] = []
    for text in texts:
        if not is_legend_title(str(text.get("value") or "")):
            continue
        box = item_bbox(text) or _center_box(item_center(text))
        if box is None:
            continue
        seats.append(title_seat_box(box))
    return seats


def _structure_corner_seat(
    view_bbox: Sequence[float],
    texts: Sequence[Mapping[str, Any]],
) -> tuple[float, float, float, float] | None:
    """无「图例」标题时：西南页角有样品名才开座。柱表 / 图签不是图例。"""

    if len(view_bbox) < 4:
        return None
    windows = sheet_corner_windows(view_bbox)
    sw = windows.get("sw")
    if sw is None:
        return None
    corner = [
        text
        for text in texts
        if item_center(text) is not None and point_in_box(item_center(text), sw)
    ]
    values = [str(item.get("value") or "") for item in corner]
    if any(marker in values for marker in SCHEDULE_MARKERS):
        return None
    if any(marker in values for marker in TITLE_BLOCK_MARKERS):
        return None
    sample_names = {value for value in values if is_legend_sample_name(value)}
    if len(sample_names) < 2:
        return None
    return sw


def _naming_texts(
    texts: Sequence[Mapping[str, Any]],
    seats: Sequence[Sequence[float]],
) -> list[dict[str, Any]]:
    found = [
        dict(text)
        for text in texts
        if is_naming_text(str(text.get("value") or ""))
        and in_any_seat(item_center(text), seats)
    ]
    return _merge_row_fragments(found)


def _merge_row_fragments(
    texts: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """同一行相邻单字拼回样品名（地+漏→地漏）。不是就近搜索。"""

    items = [dict(item) for item in texts]
    used: set[int] = set()
    merged: list[dict[str, Any]] = []
    for index, item in enumerate(items):
        if index in used:
            continue
        value = str(item.get("value") or "").replace(" ", "")
        box = item_bbox(item)
        center = item_center(item)
        if box is None or center is None or len(value) > 2:
            merged.append(item)
            continue
        partner = None
        partner_index = None
        for other_index, other in enumerate(items):
            if other_index == index or other_index in used:
                continue
            other_value = str(other.get("value") or "").replace(" ", "")
            other_box = item_bbox(other)
            other_center = item_center(other)
            if other_box is None or other_center is None or len(other_value) > 2:
                continue
            if abs(other_center[1] - center[1]) > max(float(box[3] - box[1]), 1.0):
                continue
            gap = abs(other_center[0] - center[0])
            if gap > 4.0 * max(float(box[3] - box[1]), 1.0):
                continue
            partner = other
            partner_index = other_index
            break
        if partner is None or partner_index is None:
            merged.append(item)
            continue
        used.add(index)
        used.add(partner_index)
        left, right = (item, partner) if center[0] <= item_center(partner)[0] else (partner, item)
        left_box = item_bbox(left)
        right_box = item_bbox(right)
        combined = dict(left)
        combined["value"] = (
            str(left.get("value") or "").replace(" ", "")
            + str(right.get("value") or "").replace(" ", "")
        )
        if left_box is not None and right_box is not None:
            combined["bbox"] = [
                min(left_box[0], right_box[0]),
                min(left_box[1], right_box[1]),
                max(left_box[2], right_box[2]),
                max(left_box[3], right_box[3]),
            ]
            combined["center"] = (
                (combined["bbox"][0] + combined["bbox"][2]) / 2.0,
                (combined["bbox"][1] + combined["bbox"][3]) / 2.0,
            )
        merged.append(combined)
    return merged


def _pair_row_unique(
    namings: Sequence[Mapping[str, Any]],
    hosts: Sequence[Mapping[str, Any]],
) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """座内：命名文字左行带里唯一簇才绑。0 或 2+ 都不绑。"""

    pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
    used: set[str] = set()
    for text in namings:
        box = item_bbox(text)
        if box is None:
            continue
        band = row_left_band(box)
        clusters = _unique_clusters(
            [host for host in hosts if _host_in_box(host, band)],
            used,
        )
        if len(clusters) != 1:
            continue
        host = clusters[0]
        key = _host_key(host)
        if key in used:
            continue
        used.add(key)
        pairs.append((dict(text), host))
    return pairs


def _unique_clusters(
    hosts: Sequence[Mapping[str, Any]],
    used: set[str],
) -> list[dict[str, Any]]:
    clusters: list[list[Mapping[str, Any]]] = []
    for host in hosts:
        if _host_key(host) in used:
            continue
        center = item_center(host)
        if center is None:
            continue
        placed = False
        for cluster in clusters:
            other = item_center(cluster[0])
            if other is None:
                continue
            if ((center[0] - other[0]) ** 2 + (center[1] - other[1]) ** 2) ** 0.5 <= CLUSTER_TOL:
                cluster.append(host)
                placed = True
                break
        if not placed:
            clusters.append([host])
    return [_prefer_host(cluster) for cluster in clusters]


def _prefer_host(cluster: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    ranked = sorted(
        cluster,
        key=lambda item: (
            0 if str(item.get("graphic_kind") or "") == "insert" else 1,
            0 if str(item.get("dxf") or "").upper() == "INSERT" else 1,
            str(item.get("handle") or ""),
        ),
    )
    chosen = dict(ranked[0])
    tags: set[str] = set()
    for item in cluster:
        tags.update(feature_tags(item))
    chosen["feature_tags"] = tuple(sorted(tags))
    chosen["cluster_handles"] = [
        str(item.get("handle") or "") for item in ranked if item.get("handle")
    ]
    return chosen


def _hosts_from_sheet(
    sheet: Any,
    seats: Sequence[Sequence[float]],
    *,
    inside: bool,
) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for record in getattr(sheet, "_records", ()):
        raw = record.as_dict() if hasattr(record, "as_dict") else dict(record)
        kind = str(raw.get("graphic_kind") or "").lower()
        dxf = str(raw.get("dxf") or "").upper()
        if kind not in HOST_KINDS and dxf not in {"INSERT", "HATCH", "SOLID", "CIRCLE"}:
            continue
        host = _normalize_host(raw)
        center = item_center(host)
        if center is None:
            continue
        seated = in_any_seat(center, seats) if seats else False
        if seated != inside:
            continue
        found.append(host)
    return found


def _normalize_host(raw: Mapping[str, Any]) -> dict[str, Any]:
    host = dict(raw)
    box = item_bbox(host)
    if box is not None and item_center(host) is None:
        host["center"] = ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0)
    host["name"] = str(host.get("block_name") or host.get("name") or host.get("handle") or "")
    return host


def _sample_from_pair(
    drawing: str,
    text: Mapping[str, Any],
    host: Mapping[str, Any],
    plan_hosts: Sequence[Mapping[str, Any]],
    revision: str,
    index: int,
) -> dict[str, Any]:
    tags = tuple(host.get("feature_tags") or feature_tags(host))
    plan_repeat = _plan_repeat(host, plan_hosts)
    status = "plan_confirmed" if plan_repeat >= MIN_PLAN_REPEAT else "named_paired"
    text_source = _source_id(text, revision)
    host_source = _source_id(host, revision)
    center = item_center(text)
    return {
        "schema_id": SAMPLE_SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "sample_id": f"legend-sample:{revision}:{index:04d}",
        "status": status,
        "basis": "legend_title_row",
        "name": str(text.get("value") or "").strip(),
        "drawing_number": drawing,
        "source_record_id": text_source,
        "occurrence_id": str(text.get("occurrence_id") or f"occurrence:legend/{drawing}/{index}"),
        "center": list(center) if center else None,
        "bbox": list(item_bbox(text) or ()),
        "features": list(tags),
        "plan_repeat": plan_repeat,
        "graphic": {
            "source_record_id": host_source,
            "handle": str(host.get("handle") or ""),
            "block_name": str(host.get("block_name") or "") or None,
            "graphic_kind": str(host.get("graphic_kind") or host.get("dxf") or ""),
            "center": list(item_center(host) or ()),
        },
        "evidence_refs": _merge_refs([(text_source, host_source)]),
        "recognition_basis": {
            "method": RULE_ID,
            "nearest_text": False,
            "nearest_object": False,
            "layer_as_hard_gate": False,
        },
    }


def _sample_from_other(
    drawing: str,
    item: Mapping[str, Any],
    revision: str,
    index: int,
) -> dict[str, Any]:
    source = _source_id(item, revision)
    center = item_center(item)
    return {
        "schema_id": SAMPLE_SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "sample_id": f"legend-sample:{revision}:{index:04d}",
        "status": "named_unpaired",
        "basis": "page_corner_sample_name",
        "name": str(item.get("value") or "").strip(),
        "drawing_number": drawing,
        "source_record_id": source,
        "occurrence_id": str(
            item.get("occurrence_id") or f"occurrence:legend/{drawing}/{index}"
        ),
        "center": list(center) if center else None,
        "bbox": list(item_bbox(item) or item.get("bbox") or ()),
        "features": [],
        "plan_repeat": 0,
        "graphic": {},
        "from_annotation_other": True,
        "evidence_refs": _merge_refs([(source,)]),
        "recognition_basis": {
            "method": RULE_ID,
            "nearest_text": False,
            "nearest_object": False,
            "layer_as_hard_gate": False,
        },
    }


def _plan_repeat(
    host: Mapping[str, Any],
    plan_hosts: Sequence[Mapping[str, Any]],
) -> int:
    name = str(host.get("block_name") or "")
    if not name or name in ANON_BLOCK:
        return 0
    return sum(1 for item in plan_hosts if str(item.get("block_name") or "") == name)


def _other_is_sample(
    item: Mapping[str, Any],
    seats: Sequence[Sequence[float]],
) -> bool:
    value = str(item.get("value") or "")
    if not is_legend_sample_name(value):
        return False
    center = item_center(item)
    return in_any_seat(center, seats)


def _seat_record(
    drawing: str,
    box: Sequence[float],
    texts: Sequence[Mapping[str, Any]],
    revision: str,
    index: int,
) -> dict[str, Any]:
    titles = [
        text
        for text in texts
        if is_legend_title(str(text.get("value") or ""))
        and in_any_seat(item_center(text), [box])
    ]
    title = titles[0] if titles else None
    source = _source_id(title, revision) if title else (
        f"source-record:libredwg:{revision}:{_token_handle(f'{drawing}-seat-{index}')}"
    )
    return {
        "drawing_number": drawing,
        "bbox": [round(float(value), 3) for value in box],
        "origin": "legend_title" if title else "page_corner_sample_name",
        "title": str(title.get("value") or "") if title else "",
        "source_record_id": source,
        "occurrence_id": (
            str(title.get("occurrence_id") or "")
            if title
            else f"occurrence:legend-seat/{drawing}/{index}"
        ),
        "evidence_refs": _merge_refs([(source,)]),
    }


def _load_annotation_others(root: Path) -> list[dict[str, Any]]:
    path = root / "components" / "annotation_extractor" / "observations.jsonl"
    if not path.is_file():
        return []
    found: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if not text:
            continue
        row = json.loads(text)
        drawing = str(row.get("drawing_number") or "")
        for item in row.get("annotations") or ():
            if not isinstance(item, Mapping):
                continue
            if str(item.get("kind") or "") != "other":
                continue
            record = dict(item)
            record["drawing_number"] = drawing
            found.append(record)
    return found


def _other_key(item: Mapping[str, Any]) -> str:
    return "|".join(
        (
            str(item.get("drawing_number") or ""),
            str(item.get("source_record_id") or item.get("handle") or ""),
            str(item.get("value") or ""),
            _point_token(item_center(item)),
        )
    )


def _text_key(item: Mapping[str, Any]) -> str:
    return "|".join(
        (
            str(item.get("handle") or ""),
            str(item.get("source_record_id") or ""),
            str(item.get("value") or "").replace(" ", ""),
        )
    )


def _host_key(host: Mapping[str, Any]) -> str:
    return str(host.get("handle") or host.get("source_record_id") or id(host))


def _host_in_box(host: Mapping[str, Any], box: Sequence[float]) -> bool:
    center = item_center(host)
    return center is not None and point_in_box(center, box)


def _source_id(item: Mapping[str, Any] | None, revision: str) -> str:
    if item is None:
        return f"source-record:libredwg:{revision}:{_token_handle('legend')}"
    raw = str(item.get("source_record_id") or "")
    if re.match(r"^source-record:libredwg:[0-9a-f]+:[0-9A-Fa-f]+$", raw):
        return raw
    handle = str(item.get("handle") or "")
    if handle:
        token = handle.split(":")[-1]
        return f"source-record:libredwg:{revision}:{token}"
    return f"source-record:libredwg:{revision}:{_token_handle(str(item.get('value') or 'legend'))}"


def _line_kind(host: Mapping[str, Any]) -> str:
    resolved = host.get("linetype_resolved")
    if isinstance(resolved, Mapping):
        kind = str(resolved.get("line_kind") or "").strip()
        if kind:
            return kind
    return ""


def _is_solid_hatch(host: Mapping[str, Any]) -> bool:
    name = str(
        host.get("pattern") or host.get("pattern_name") or host.get("name") or ""
    ).upper()
    return name == "SOLID" or str(host.get("dxf") or "").upper() == "SOLID"


def _center_box(
    center: Sequence[float] | None,
) -> tuple[float, float, float, float] | None:
    if center is None or len(center) < 2:
        return None
    return (float(center[0]), float(center[1]), float(center[0]), float(center[1]))


def _revision_key(root: Path) -> str:
    path = root / "presenter-view" / "manifest.json"
    if path.is_file():
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            payload = {}
        rev = str(payload.get("revision_key") or "")
        if re.fullmatch(r"[0-9a-f]+", rev):
            return rev
    return "unknown"


def _token_handle(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:8].upper()


def _point_token(point: Sequence[float] | None) -> str:
    if point is None or len(point) < 2:
        return ""
    return f"{float(point[0]):.3f},{float(point[1]):.3f}"


def _merge_refs(groups: Sequence[Sequence[Any]]) -> list[str]:
    found: list[str] = []
    for group in groups:
        for item in group:
            text = str(item or "").strip()
            if (
                text
                and text not in found
                and (
                    text.startswith("source-record:")
                    or text.startswith("occurrence:")
                    or text.startswith("cad:")
                )
            ):
                found.append(text)
    return found


def _dump(payload: Mapping[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
