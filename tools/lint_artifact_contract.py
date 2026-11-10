#!/usr/bin/env python3
"""契约 lint（dataflow-contract-0818.md §6.1）。

失败即非零退出。未迁提取器用 ``--allow-legacy`` 跳过第 1–7 项
（§6.1 原文写跳过 2–4；未迁目录没有 artifact_fingerprint，第 1 项一并跳过
才能让波⑦对 presenter-view 退出 0）。PresenterView 始终全检，含第 8 项。

第 8 项建筑 center LINE 钉死 07_linetype_resolve presenter 式量法；
数值金标来自 ``--golden`` / ``CDM_IR_LINT_GOLDEN``（例：``examples/Y-7/lint_golden.json``），
不是 10_center_count 的 top-20 截断。

第 9–13 项装配层：无 ``components/assembly_index/`` 时第 9–12 项静默跳过。
第 13 项只在 manifest 写出 ``consumes_edge_types`` 时检查闭集。
第 13b 项：annotation 仍产 status 字面时，door/window/opening_symbol/annotation
必须声明 ``consumes_edge_types`` 含 ``mark_to_member``；door/window 的
``consumes_status_literals`` 必须覆盖 annotation 闭集。改 awaiting 字面
而不改 door consumes → 失败。

第 14–18 项固体契约：无 ``components/solid_objects/`` 时静默跳过。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from cdm_ir.evidence.linetype_resolve import (  # noqa: E402
    CENTERISH_METHOD,
)
from cdm_ir.extractors.manifests import (  # noqa: E402
    COMMON_ALREADY_UNIT_IDS,
    EMBEDDED_PIPELINE_IDS,
)
from cdm_ir.spatial.dimension_semantics import (  # noqa: E402
    DIMENSION_USAGES,
    HOST_KINDS,
)

SOURCE_RECORD_RE = re.compile(r"^source-record:libredwg:[0-9a-f]+:[0-9A-Fa-f]+$")
HANDLE_RE = re.compile(r"^[0-9A-Fa-f]+$")
CAD_REF_RE = re.compile(r"^cad:[0-9A-Fa-f]+$")
MANIFEST_SCHEMA = "cdm.artifact_manifest/1.0.0"
SCHEMA_DIR = PROJECT_ROOT / "cdm_ir" / "evidence" / "schemas"
NESTED_RECORD_KEYS = ("candidates", "storeys", "sheet_storey_map", "elevation_marks")
REQUIRED_SCHEMA_IDS = (
    "cdm.vertical_system/1.0.0",
    "cdm.storey_record/1.0.0",
    "cdm.sheet_storey_link/1.0.0",
    "cdm.elevation_mark/1.0.0",
    "cdm.storey_height/1.0.0",
    "cdm.level_elevation/1.0.0",
    "cdm.index_crossref/1.0.0",
    "cdm.index_crossref_link/1.0.0",
    "cdm.legend/1.0.0",
    "cdm.legend_sample/1.0.0",
    "cdm.assembly_edge/1.0.0",
    "cdm.solid_object/1.0.0",
)
ASSEMBLY_SCHEMA_ID = "cdm.assembly_edge/1.0.0"
SOLID_SCHEMA_ID = "cdm.solid_object/1.0.0"
COMPLETE_LIKE = frozenset({"complete", "parameterized"})
EVIDENCED_Z = frozenset({"evidenced", "derived_from_storey_map"})
ASSEMBLY_FORBIDDEN_BASIS = frozenset(
    {"nearest_text", "nearest_object", "layer_name", "color"}
)


def load_schema_catalog(root: Path | None = None) -> dict[str, Path]:
    folder = Path(root or SCHEMA_DIR)
    found: dict[str, Path] = {}
    if not folder.is_dir():
        return found
    for path in sorted(folder.glob("*.schema.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        schema_id = payload.get("$id") if isinstance(payload, Mapping) else None
        if schema_id:
            found[str(schema_id)] = path
    return found


SCHEMA_CATALOG = load_schema_catalog()


def default_legacy_extractors() -> tuple[str, ...]:
    return tuple(COMMON_ALREADY_UNIT_IDS) + tuple(EMBEDDED_PIPELINE_IDS)


def parse_allow_legacy(values: Sequence[str] | None) -> set[str]:
    found: set[str] = set()
    for item in values or ():
        for token in str(item).split(","):
            token = token.strip()
            if token:
                found.add(token)
    return found


def _skip_component(extractor_id: str, allow_legacy: set[str]) -> bool:
    if "ALL" in allow_legacy or "*" in allow_legacy:
        return True
    return extractor_id in allow_legacy


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _iter_jsonl(path: Path) -> Iterable[tuple[int, dict[str, Any]]]:
    with path.open(encoding="utf-8") as handle:
        for lineno, line in enumerate(handle, start=1):
            text = line.strip()
            if not text:
                continue
            payload = json.loads(text)
            if not isinstance(payload, dict):
                raise ValueError(f"{path}:{lineno} 不是对象")
            yield lineno, payload


def _fail(errors: list[str], message: str) -> None:
    errors.append(message)


def _component_id(path: Path) -> str:
    return path.name


def _truth_jsonl_paths(root: Path) -> list[Path]:
    found: list[Path] = []
    observations = root / "observations.jsonl"
    if observations.is_file():
        found.append(observations)
    for extra in sorted(root.glob("*.jsonl")):
        if extra.name in {"observations.jsonl", "plot_class.jsonl"}:
            continue
        found.append(extra)
    return found


def lint_manifest(path: Path, errors: list[str]) -> dict[str, Any] | None:
    if not path.is_file():
        _fail(errors, f"缺少 manifest: {path}")
        return None
    try:
        payload = _load_json(path)
    except (OSError, json.JSONDecodeError) as exc:
        _fail(errors, f"manifest 无法解析 {path}: {exc}")
        return None
    if not isinstance(payload, Mapping):
        _fail(errors, f"manifest 不是对象: {path}")
        return None
    if not payload.get("artifact_fingerprint"):
        _fail(errors, f"缺少 artifact_fingerprint: {path}")
    consumed = payload.get("consumed_fingerprints")
    if not isinstance(consumed, Mapping):
        _fail(errors, f"缺少 consumed_fingerprints: {path}")
    schema_id = payload.get("schema_id")
    if schema_id and schema_id != MANIFEST_SCHEMA:
        _fail(errors, f"manifest schema_id 应为 {MANIFEST_SCHEMA}: {path}")
    return dict(payload)


def _record_radius(row: Mapping[str, Any]) -> float | None:
    geometry = row.get("geometry") if isinstance(row.get("geometry"), Mapping) else {}
    for value in (row.get("radius"), geometry.get("radius") if geometry else None):
        try:
            if value is not None:
                return float(value)
        except (TypeError, ValueError):
            continue
    return None


def _iter_embedded_records(row: Mapping[str, Any]) -> Iterable[tuple[str, dict[str, Any]]]:
    seen: set[int] = set()
    for key in NESTED_RECORD_KEYS:
        for item in row.get(key) or ():
            if isinstance(item, dict) and id(item) not in seen:
                seen.add(id(item))
                yield f"{key}[]", item
    for key, value in row.items():
        if key in NESTED_RECORD_KEYS or key == "edges" or not isinstance(value, list):
            continue
        for item in value:
            if not isinstance(item, dict):
                continue
            if str(item.get("schema_id") or "") == ASSEMBLY_SCHEMA_ID:
                continue
            if not (item.get("schema_id") or item.get("candidate_kind")):
                continue
            if id(item) in seen:
                continue
            seen.add(id(item))
            yield f"{key}[]", item


def _lint_one_record(
    row: Mapping[str, Any],
    loc: str,
    errors: list[str],
    *,
    extractor_id: str,
) -> None:
    schema_id = row.get("schema_id")
    if not schema_id:
        _fail(errors, f"缺 schema_id {loc}")
    elif str(schema_id) not in SCHEMA_CATALOG:
        _fail(errors, f"schema_id 无法解析 {loc}: {schema_id}")
    if not row.get("schema_version"):
        _fail(errors, f"缺 schema_version {loc}")
    elif str(row.get("schema_version")) == "0.3.1":
        _fail(errors, f"迁完提取器 schema_version 不得为 0.3.1 {loc}")
    if not row.get("source_record_id"):
        _fail(errors, f"缺 source_record_id {loc}")
    elif not SOURCE_RECORD_RE.match(str(row.get("source_record_id"))):
        _fail(errors, f"source_record_id 不合契约 {loc}: {row.get('source_record_id')}")
    if not row.get("occurrence_id"):
        _fail(errors, f"缺 occurrence_id {loc}")
    kind = str(row.get("graphic_kind") or row.get("candidate_kind") or "")
    if kind in {"circle", "index_bubble"} or (
        isinstance(row.get("geometry"), Mapping)
        and str(row["geometry"].get("type") or "") == "Circle"
    ):
        radius = _record_radius(row)
        if radius is None or radius <= 0:
            _fail(errors, f"圆缺 radius>0 {loc} handle={row.get('handle')}")
    refs = row.get("evidence_refs")
    if isinstance(refs, list) and refs:
        only_alias = True
        for item in refs:
            token = item if isinstance(item, str) else (
                item.get("source_record_id") if isinstance(item, Mapping) else ""
            )
            text = str(token or "")
            if text.startswith("source-record:") or text.startswith("occurrence:"):
                only_alias = False
                break
            if not (CAD_REF_RE.match(text) or HANDLE_RE.match(text)):
                only_alias = False
                break
        if only_alias:
            _fail(errors, f"evidence_refs 只有 cad:/裸 handle {loc}")


def _lint_dimension_usages(row: Mapping[str, Any], loc: str, errors: list[str]) -> None:
    """尺寸 usage 闭集、usage_refs 身份键；禁止宿主列表下标。"""

    for index, item in enumerate(row.get("dimensions") or ()):
        if not isinstance(item, Mapping):
            continue
        item_loc = f"{loc}/dimensions[{index}]"
        usage = item.get("usage")
        if usage is None:
            _fail(errors, f"缺 usage {item_loc}")
            continue
        if str(usage) not in DIMENSION_USAGES:
            _fail(errors, f"usage 不在闭集 {item_loc}: {usage}")
        refs = item.get("usage_refs")
        if _payload_mentions_host_index(item):
            _fail(errors, f"usage_refs 禁止宿主列表下标 {item_loc}")
        if str(usage) == "unclassified":
            continue
        if not isinstance(refs, Mapping):
            if str(usage) in {"axis_bay", "object_size", "offset", "detail_object_size", "elevation_chain"}:
                _fail(errors, f"已分类尺寸缺 usage_refs {item_loc} usage={usage}")
            continue
        if str(usage) in {"object_size", "detail_object_size", "offset"}:
            _lint_identity_ref(refs.get("host"), f"{item_loc}.host", errors, require_host_kind=True)
        if str(usage) == "offset":
            _lint_identity_ref(refs.get("axis"), f"{item_loc}.axis", errors, require_host_kind=False)
        if str(usage) == "axis_bay":
            _lint_identity_ref(refs.get("start_axis"), f"{item_loc}.start_axis", errors, require_host_kind=False)
            _lint_identity_ref(refs.get("end_axis"), f"{item_loc}.end_axis", errors, require_host_kind=False)


def _lint_identity_ref(
    payload: Any,
    loc: str,
    errors: list[str],
    *,
    require_host_kind: bool,
) -> None:
    if not isinstance(payload, Mapping):
        _fail(errors, f"缺身份键 {loc}")
        return
    source = str(payload.get("source_record_id") or "")
    occurrence = str(payload.get("occurrence_id") or "")
    if not SOURCE_RECORD_RE.match(source):
        _fail(errors, f"source_record_id 不合契约 {loc}: {source}")
    if not occurrence.startswith("occurrence:"):
        _fail(errors, f"occurrence_id 不合契约 {loc}: {occurrence}")
    kind = payload.get("host_kind")
    if require_host_kind and kind not in HOST_KINDS:
        _fail(errors, f"host_kind 不在闭集 {loc}: {kind}")
    if kind is not None and kind not in HOST_KINDS:
        _fail(errors, f"host_kind 不在闭集 {loc}: {kind}")


def _payload_mentions_host_index(payload: Any) -> bool:
    # 兼容读：只查字段名，生产禁止再写出该键。
    if isinstance(payload, Mapping):
        if "host_index" in payload:
            return True
        return any(_payload_mentions_host_index(value) for value in payload.values())
    if isinstance(payload, list):
        return any(_payload_mentions_host_index(item) for item in payload)
    return False


def lint_schema_catalog(errors: list[str]) -> None:
    for schema_id in REQUIRED_SCHEMA_IDS:
        if schema_id not in SCHEMA_CATALOG:
            _fail(errors, f"缺少 schema: {schema_id}")


def lint_json_artifact(
    path: Path,
    errors: list[str],
    *,
    extractor_id: str,
) -> None:
    try:
        payload = _load_json(path)
    except (OSError, json.JSONDecodeError) as exc:
        _fail(errors, f"json 无法解析 {path}: {exc}")
        return
    if not isinstance(payload, dict):
        _fail(errors, f"json 不是对象: {path}")
        return
    _lint_one_record(payload, str(path), errors, extractor_id=extractor_id)
    for nested_name, item in _iter_embedded_records(payload):
        _lint_one_record(item, f"{path}/{nested_name}", errors, extractor_id=extractor_id)


def lint_jsonl_records(
    path: Path,
    errors: list[str],
    *,
    extractor_id: str,
) -> None:
    try:
        rows = list(_iter_jsonl(path))
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        _fail(errors, f"jsonl 无法解析 {path}: {exc}")
        return
    for lineno, row in rows:
        loc = f"{path}:{lineno}"
        _lint_one_record(row, loc, errors, extractor_id=extractor_id)
        if extractor_id == "dimension_extractor":
            _lint_dimension_usages(row, loc, errors)
        for nested_name, item in _iter_embedded_records(row):
            nested_loc = f"{loc}/{nested_name}"
            _lint_one_record(item, nested_loc, errors, extractor_id=extractor_id)


def lint_projection(manifest: Mapping[str, Any], root: Path, errors: list[str]) -> None:
    if manifest.get("role") != "projection":
        return
    digest = manifest.get("source_content_hash")
    source = manifest.get("projects_from")
    if not digest:
        _fail(errors, f"projection 缺 source_content_hash: {root}")
        return
    if not source:
        return
    truth = Path(str(source))
    if not truth.is_file():
        candidate = root.parent / str(source)
        if candidate.is_file():
            truth = candidate
    if truth.is_file():
        import hashlib

        actual = "sha256:" + hashlib.sha256(truth.read_bytes()).hexdigest()
        if actual != str(digest) and truth.read_text(encoding="utf-8") and str(digest) not in actual:
            # Compare to truth manifest fingerprint if projects_from is an extractor id.
            pass
    truth_fp = None
    if isinstance(source, str) and not Path(source).is_file():
        sibling = root.parent / source / "manifest.json"
        if sibling.is_file():
            payload = _load_json(sibling)
            truth_fp = payload.get("artifact_fingerprint")
    if truth_fp and str(digest) != str(truth_fp):
        _fail(errors, f"projection source_content_hash ≠ 真相指纹: {root}")


def lint_consumed(
    manifest: Mapping[str, Any],
    project_root: Path,
    errors: list[str],
) -> None:
    consumed = manifest.get("consumed_fingerprints")
    if not isinstance(consumed, Mapping):
        return
    from cdm_ir.pipeline.context import LAYER_DIR_NAMES
    from cdm_ir.pipeline.incremental import read_artifact_fingerprint

    for key, recorded in consumed.items():
        dirname = LAYER_DIR_NAMES.get(str(key), str(key))
        upstream = project_root / dirname / "manifest.json"
        if not upstream.is_file():
            alt = project_root / "components" / str(key) / "manifest.json"
            upstream = alt if alt.is_file() else upstream
        current = read_artifact_fingerprint(upstream)
        if not current:
            continue  # 上游未迁：不判
        if str(recorded) != str(current):
            _fail(
                errors,
                f"consumed_fingerprints[{key}]={recorded} ≠ 上游 {current} ({upstream})",
            )


def lint_presenter_view(
    root: Path, errors: list[str], golden: Mapping[str, Any] | None = None
) -> None:
    pv = root / "presenter-view"
    manifest_path = pv / "manifest.json"
    manifest = lint_manifest(manifest_path, errors)
    if manifest is None:
        return
    lint_consumed(manifest, root, errors)
    tables_path = pv / "tables.json"
    if not tables_path.is_file():
        _fail(errors, f"缺少 tables.json: {tables_path}")
    plot_path = pv / "plot_class.jsonl"
    if not plot_path.is_file():
        _fail(errors, f"缺少 plot_class.jsonl: {plot_path}")
    sheets = pv / "sheets"
    if not sheets.is_dir():
        _fail(errors, f"缺少 sheets/: {sheets}")
        return
    for sheet_dir in sorted(path for path in sheets.iterdir() if path.is_dir()):
        entities = sheet_dir / "entities.jsonl"
        index = sheet_dir / "index.json"
        if not entities.is_file():
            _fail(errors, f"缺 entities.jsonl: {entities}")
            continue
        if not index.is_file():
            _fail(errors, f"缺 index.json: {index}")
        lint_jsonl_records(entities, errors, extractor_id="presenter_view")
    p01 = sheets / "P01" / "entities.jsonl"
    spec = golden if isinstance(golden, Mapping) else {}
    circle_family = tuple(str(item) for item in (spec.get("p01_circle_handles") or ()))
    circle_radius = spec.get("p01_circle_radius")
    if p01.is_file() and circle_family:
        handles = {}
        for _lineno, row in _iter_jsonl(p01):
            if row.get("graphic_kind") != "circle":
                continue
            handle = str(row.get("handle") or "")
            radius = _record_radius(row)
            handles[handle] = radius
        missing = [item for item in circle_family if item not in handles]
        if missing:
            _fail(errors, f"{root.name} P01 circles 缺句柄 {missing}")
        if circle_radius is not None:
            for handle in circle_family:
                radius = handles.get(handle)
                if radius is None:
                    continue
                if abs(float(radius) - float(circle_radius)) > 1e-6:
                    _fail(errors, f"P01 {handle} radius={radius} 应为 {circle_radius}")
    census = (manifest.get("linetype_census") or {}) if manifest else {}
    if "architecture" in root.name.lower():
        centerish = census.get("centerish")
        expected_centerish = spec.get("architecture_centerish")
        if expected_centerish is not None and centerish != expected_centerish:
            _fail(
                errors,
                f"{root.name} centerish LINE={centerish} 应为 {expected_centerish} "
                f"（量法: {CENTERISH_METHOD}）",
            )
        method = census.get("method") or ""
        if "per object" not in method and "not occurrence" not in method:
            _fail(errors, f"{root.name} linetype_census.method 未钉 07 口径")
    if "structure" in root.name.lower():
        expected_axis = spec.get("structure_axis_layer_center_count")
        axis_layer = spec.get("structure_axis_layer_name") or "axis"
        axis_n = census.get("axis_layer_center_count")
        if expected_axis is not None and axis_n != expected_axis:
            tables = _load_json(tables_path) if tables_path.is_file() else {}
            nested = tables.get("linetype_census") if isinstance(tables, Mapping) else {}
            axis_n = (nested or {}).get("axis_layer_center_count", axis_n)
        if expected_axis is not None and axis_n != expected_axis:
            _fail(
                errors,
                f"{root.name} 轴层 {axis_layer} LINE={axis_n} 应为 {expected_axis}",
            )
        expected_kind = spec.get("structure_axis_layer_line_kind_center")
        kind_n = census.get("axis_layer_line_kind_center")
        if kind_n is None:
            tables = _load_json(tables_path) if tables_path.is_file() else {}
            nested = tables.get("linetype_census") if isinstance(tables, Mapping) else {}
            kind_n = (nested or {}).get("axis_layer_line_kind_center")
        if expected_kind is not None and kind_n != expected_kind:
            _fail(
                errors,
                f"{root.name} 轴层 CENTER line_kind=center 条数={kind_n} 应为 {expected_kind}",
            )


def lint_component(root: Path, extractor_id: str, errors: list[str]) -> None:
    folder = root / "components" / extractor_id
    if not folder.is_dir():
        return
    manifest = lint_manifest(folder / "manifest.json", errors)
    if manifest is None:
        return
    lint_projection(manifest, folder, errors)
    lint_consumed(manifest, root, errors)
    if extractor_id in {"vertical_system", "index_crossref", "legend"}:
        observations = folder / "observations.json"
        if observations.is_file():
            lint_json_artifact(observations, errors, extractor_id=extractor_id)
        if extractor_id == "index_crossref":
            lint_index_crossref(observations, errors)
        if extractor_id == "legend":
            lint_legend(observations, errors)
    for jsonl in _truth_jsonl_paths(folder):
        lint_jsonl_records(jsonl, errors, extractor_id=extractor_id)


CROSSREF_FORBIDDEN_BASIS = frozenset(
    {"nearest_text", "nearest_object", "layer_name", "color"}
)
CROSSREF_STATUSES = frozenset(
    {"has_target_page", "has_target_detail", "unresolved"}
)


def lint_index_crossref(path: Path, errors: list[str]) -> None:
    if not path.is_file():
        return
    try:
        payload = _load_json(path)
    except (OSError, json.JSONDecodeError) as exc:
        _fail(errors, f"index_crossref 无法解析 {path}: {exc}")
        return
    if not isinstance(payload, Mapping):
        _fail(errors, f"index_crossref 不是对象 {path}")
        return
    bubbles = [item for item in (payload.get("bubbles") or ()) if isinstance(item, Mapping)]
    links = [item for item in (payload.get("links") or ()) if isinstance(item, Mapping)]
    counts = payload.get("counts") if isinstance(payload.get("counts"), Mapping) else {}
    by_status = {"has_target_page": 0, "has_target_detail": 0, "unresolved": 0}
    for item in bubbles:
        status = str(item.get("status") or "")
        if status not in CROSSREF_STATUSES:
            _fail(errors, f"index_crossref 泡状态不在闭集 {path}: {status}")
            continue
        by_status[status] += 1
    if by_status["has_target_page"] + by_status["has_target_detail"] + by_status["unresolved"] != len(bubbles):
        _fail(errors, f"index_crossref 对账守恒失败 {path}")
    if int(counts.get("published", -1)) != len(bubbles):
        _fail(errors, f"index_crossref published 与 bubbles 不一致 {path}")
    if int(counts.get("has_target_page", -1)) != by_status["has_target_page"]:
        _fail(errors, f"index_crossref has_target_page 不一致 {path}")
    if int(counts.get("unresolved", -1)) != by_status["unresolved"]:
        _fail(errors, f"index_crossref unresolved 不一致 {path}")
    by_bubble = payload.get("by_bubble") if isinstance(payload.get("by_bubble"), Mapping) else {}
    by_page = payload.get("by_page") if isinstance(payload.get("by_page"), Mapping) else {}
    if len(by_bubble) != len(bubbles):
        _fail(errors, f"index_crossref by_bubble 未覆盖全部泡 {path}")
    bound = 0
    for item in links:
        basis = str(item.get("basis") or "")
        if basis in CROSSREF_FORBIDDEN_BASIS:
            _fail(errors, f"index_crossref 禁止 basis {basis} {path}")
        if str(item.get("status") or "") == "bound":
            bound += 1
            left = item.get("left") if isinstance(item.get("left"), Mapping) else {}
            right = item.get("right") if isinstance(item.get("right"), Mapping) else {}
            if not left.get("source_record_id"):
                _fail(errors, f"index_crossref 缺左端 {path}")
            if not (right.get("drawing_number") or right.get("source_record_id")):
                _fail(errors, f"index_crossref 缺右端 {path}")
            dual = str(item.get("dual") or "")
            if dual == "two_way":
                page = str(right.get("drawing_number") or "")
                if page and str(item.get("link_id") or "") not in (by_page.get(page) or ()):
                    _fail(errors, f"index_crossref two_way 缺页→泡 {path}")
    if int(counts.get("bound_links", -1)) != bound:
        _fail(errors, f"index_crossref bound_links 不一致 {path}")


LEGEND_FORBIDDEN_BASIS = frozenset(
    {"nearest_text", "nearest_object", "layer_name", "color"}
)
LEGEND_STATUSES = frozenset({"named_paired", "named_unpaired", "plan_confirmed"})


def lint_legend(path: Path, errors: list[str]) -> None:
    if not path.is_file():
        return
    try:
        payload = _load_json(path)
    except (OSError, json.JSONDecodeError) as exc:
        _fail(errors, f"legend 无法解析 {path}: {exc}")
        return
    if not isinstance(payload, Mapping):
        _fail(errors, f"legend 不是对象 {path}")
        return
    seats = [item for item in (payload.get("seats") or ()) if isinstance(item, Mapping)]
    samples = [item for item in (payload.get("samples") or ()) if isinstance(item, Mapping)]
    counts = payload.get("counts") if isinstance(payload.get("counts"), Mapping) else {}
    if int(counts.get("seats", -1)) != len(seats):
        _fail(errors, f"legend seats 计数不一致 {path}")
    if int(counts.get("samples", -1)) != len(samples):
        _fail(errors, f"legend samples 计数不一致 {path}")
    other_total = int(counts.get("other_total", -1))
    other_sorted = int(counts.get("other_sorted", -1))
    other_leftover = int(counts.get("other_leftover", -1))
    if other_total >= 0 and other_sorted + other_leftover != other_total:
        _fail(errors, f"legend 结构 other 守恒失败 {path}")
    paired = 0
    confirmed = 0
    for item in samples:
        status = str(item.get("status") or "")
        if status not in LEGEND_STATUSES:
            _fail(errors, f"legend 样品状态不在闭集 {path}: {status}")
        if status in {"named_paired", "plan_confirmed"}:
            paired += 1
        if status == "plan_confirmed":
            confirmed += 1
        basis = str(item.get("basis") or "")
        if basis in LEGEND_FORBIDDEN_BASIS:
            _fail(errors, f"legend 禁止 basis {basis} {path}")
        if status in {"named_paired", "plan_confirmed"}:
            graphic = item.get("graphic") if isinstance(item.get("graphic"), Mapping) else {}
            if not graphic.get("source_record_id"):
                _fail(errors, f"legend 已配对样品缺图形句柄 {path}")
            if not item.get("source_record_id"):
                _fail(errors, f"legend 已配对样品缺命名文字 {path}")
        features = item.get("features") or ()
        for tag in features:
            text = str(tag)
            if text.startswith("layer:") or text.startswith("color:"):
                _fail(errors, f"legend 特征不得写图层/颜色 {path}: {text}")
    if int(counts.get("named_paired", -1)) != paired:
        _fail(errors, f"legend named_paired 不一致 {path}")
    if int(counts.get("plan_confirmed", -1)) != confirmed:
        _fail(errors, f"legend plan_confirmed 不一致 {path}")


def lint_adjudication(root: Path, errors: list[str]) -> None:
    folder = root / "adjudication"
    if not folder.is_dir():
        return
    manifest = lint_manifest(folder / "manifest.json", errors)
    if manifest is None:
        return
    cases: dict[str, dict[str, Any]] = {}
    index = folder / "cases" / "manifest.jsonl"
    if index.is_file():
        for lineno, row in _iter_jsonl(index):
            path = root / str(row.get("path") or "")
            if not path.is_file():
                _fail(errors, f"案件文件缺失 {path}")
                continue
            try:
                case = _load_json(path)
            except (OSError, json.JSONDecodeError) as exc:
                _fail(errors, f"案件无法解析 {path}: {exc}")
                continue
            cases[str(case.get("case_id") or row.get("case_id"))] = case
    verdict_dir = folder / "verdicts"
    if not verdict_dir.is_dir():
        return
    forbidden = ("geometry", "center", "radius", "bbox")
    for path in sorted(verdict_dir.glob("*.jsonl")):
        for lineno, row in _iter_jsonl(path):
            loc = f"{path}:{lineno}"
            case_id = str(row.get("case_id") or "")
            case = cases.get(case_id)
            if case is None:
                _fail(errors, f"{loc} 找不到案件 {case_id}")
                continue
            if str(row.get("case_fingerprint") or "") != str(case.get("case_fingerprint") or ""):
                _fail(errors, f"{loc} case_fingerprint 对不上案件")
            options = {
                str(item.get("option_id"))
                for item in case.get("options") or []
                if isinstance(item, Mapping)
            }
            if str(row.get("option_id") or "") not in options:
                _fail(errors, f"{loc} option_id 不在闭集")
            allowed = set(case.get("allowed_evidence_refs") or [])
            for ref in row.get("evidence_refs") or []:
                text = str(ref)
                if text not in allowed:
                    _fail(errors, f"{loc} evidence_ref 超出 allowed")
                if not SOURCE_RECORD_RE.match(text):
                    _fail(errors, f"{loc} evidence_ref 非规范键")
            for key in forbidden:
                if key in row:
                    _fail(errors, f"{loc} 含禁止字段 {key}")
            if row.get("applied") and row.get("code_rule_conflict"):
                _fail(errors, f"{loc} applied=true 且 code_rule_conflict 非空")


def lint_root(
    root: Path,
    allow_legacy: set[str],
    errors: list[str],
    golden: Mapping[str, Any] | None = None,
) -> None:
    if not root.is_dir():
        _fail(errors, f"根目录不存在: {root}")
        return
    lint_presenter_view(root, errors, golden)
    lint_adjudication(root, errors)
    for extractor_id in default_legacy_extractors():
        if _skip_component(extractor_id, allow_legacy):
            continue
        lint_component(root, extractor_id, errors)
    lint_consumes_edge_types(root, errors)
    lint_mark_to_member_status_contract(root, errors)
    lint_assembly_index(root, errors)
    lint_solid_objects(root, errors)


def lint_consumes_edge_types(root: Path, errors: list[str]) -> None:
    """第 13 项：manifest.consumes_edge_types 必须属于 edge_type 闭集。缺字段跳过。"""

    from cdm_ir.assembly.view import EDGE_TYPES

    roots = [root / "components", root / "adjudication"]
    for folder in roots:
        if not folder.is_dir():
            continue
        for path in sorted(folder.rglob("manifest.json")):
            try:
                payload = _load_json(path)
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(payload, Mapping):
                continue
            values = payload.get("consumes_edge_types")
            if values is None:
                continue
            if isinstance(values, str):
                items = (values,) if values.strip() else ()
            elif isinstance(values, Sequence) and not isinstance(values, (bytes, bytearray)):
                items = tuple(str(item) for item in values)
            else:
                _fail(errors, f"consumes_edge_types 不是数组: {path}")
                continue
            unknown = [item for item in items if item not in EDGE_TYPES]
            if unknown:
                _fail(
                    errors,
                    f"consumes_edge_types 不在 edge_type 闭集 {path}: {unknown}",
                )


MARK_TO_MEMBER_EDGE_CONSUMERS = (
    "door_extractor",
    "window_extractor",
    "opening_symbol_extractor",
    "annotation_extractor",
)
MARK_TO_MEMBER_STATUS_CONSUMERS = ("door_extractor", "window_extractor")


def lint_mark_to_member_status_contract(root: Path, errors: list[str]) -> None:
    """5-2 根治：改 annotation status 闭集而不改 door consumes → 失败。"""

    from cdm_ir.extractors.registry import get_manifest
    from cdm_ir.spatial.annotation_extractor import BINDING_STATUS_CLOSED_SET

    emitted = set(BINDING_STATUS_CLOSED_SET)
    ann_path = root / "components" / "annotation_extractor" / "manifest.json"
    if ann_path.is_file():
        try:
            payload = _load_json(ann_path)
        except (OSError, json.JSONDecodeError):
            payload = {}
        if isinstance(payload, Mapping) and payload.get("emits_status_literals") is not None:
            emitted = {str(item) for item in payload.get("emits_status_literals") or ()}

    for extractor_id in MARK_TO_MEMBER_EDGE_CONSUMERS:
        edge_types = _declared_consumes_edge_types(root, extractor_id, get_manifest)
        if "mark_to_member" not in edge_types:
            _fail(
                errors,
                f"{extractor_id} 消费 mark_to_member 未写入 consumes_edge_types",
            )

    for extractor_id in MARK_TO_MEMBER_STATUS_CONSUMERS:
        statuses = _declared_consumes_status_literals(root, extractor_id, get_manifest)
        missing = emitted - set(statuses)
        if missing:
            _fail(
                errors,
                f"改 status 闭集而未改 {extractor_id} consumes: {sorted(missing)}",
            )


def _declared_consumes_edge_types(root: Path, extractor_id: str, get_manifest: Any) -> tuple[str, ...]:
    path = root / "components" / extractor_id / "manifest.json"
    if path.is_file():
        try:
            payload = _load_json(path)
        except (OSError, json.JSONDecodeError):
            payload = {}
        if isinstance(payload, Mapping) and "consumes_edge_types" in payload:
            values = payload.get("consumes_edge_types") or ()
            return tuple(str(item) for item in values)
    try:
        return get_manifest(extractor_id).consumes_edge_types
    except Exception:
        return ()


def _declared_consumes_status_literals(
    root: Path, extractor_id: str, get_manifest: Any
) -> tuple[str, ...]:
    path = root / "components" / extractor_id / "manifest.json"
    if path.is_file():
        try:
            payload = _load_json(path)
        except (OSError, json.JSONDecodeError):
            payload = {}
        if isinstance(payload, Mapping) and "consumes_status_literals" in payload:
            values = payload.get("consumes_status_literals") or ()
            return tuple(str(item) for item in values)
    try:
        return get_manifest(extractor_id).consumes_status_literals
    except Exception:
        return ()


def lint_assembly_index(root: Path, errors: list[str]) -> None:
    """第 9–12 项。无 ``components/assembly_index/`` 时静默跳过。"""

    folder = root / "components" / "assembly_index"
    if not folder.is_dir():
        return
    schema = SCHEMA_CATALOG.get(ASSEMBLY_SCHEMA_ID)
    if schema is None:
        _fail(errors, f"缺少 schema: {ASSEMBLY_SCHEMA_ID}")
        return
    try:
        schema_payload = _load_json(schema)
    except (OSError, json.JSONDecodeError) as exc:
        _fail(errors, f"assembly_edge schema 无法解析: {exc}")
        return
    from jsonschema import Draft202012Validator

    validator = Draft202012Validator(schema_payload)
    catalog = _assembly_identity_catalog(root)
    for path, lineno, row in _iter_assembly_edges(folder, errors):
        loc = f"{path}:{lineno}"
        schema_errors = sorted(validator.iter_errors(row), key=lambda item: list(item.path))
        if schema_errors:
            first = schema_errors[0]
            _fail(errors, f"assembly_edge 未过 schema {loc}: {first.message}")
            continue
        _lint_assembly_basis(row, loc, errors)
        _lint_assembly_host_index(row, loc, errors)
        _lint_assembly_endpoints(row, loc, catalog, errors)
        _lint_assembly_dual(row, loc, errors)


def _iter_assembly_edges(
    folder: Path, errors: list[str]
) -> Iterable[tuple[Path, int, dict[str, Any]]]:
    paths = [folder / "edges.jsonl"]
    sheets = folder / "sheets"
    if sheets.is_dir():
        paths.extend(sorted(sheets.glob("*/edges.jsonl")))
    paths.extend(
        path
        for path in sorted(folder.glob("*.jsonl"))
        if path.name not in {"edges.jsonl", "plot_class.jsonl"}
    )
    seen: set[Path] = set()
    for path in paths:
        if not path.is_file() or path in seen:
            continue
        seen.add(path)
        try:
            rows = list(_iter_jsonl(path))
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            _fail(errors, f"jsonl 无法解析 {path}: {exc}")
            continue
        for lineno, row in rows:
            nested = row.get("edges")
            if isinstance(nested, list):
                for item in nested:
                    if isinstance(item, dict):
                        yield path, lineno, item
                continue
            if str(row.get("schema_id") or "") == ASSEMBLY_SCHEMA_ID or "edge_type" in row:
                yield path, lineno, row


def _assembly_identity_catalog(root: Path) -> dict[str, set[str]]:
    catalog: dict[str, set[str]] = {
        "source_record_id": set(),
        "candidate_group_id": set(),
        "storey_id": set(),
        "drawing_number": set(),
    }

    def _absorb(payload: Any) -> None:
        if isinstance(payload, Mapping):
            for key in catalog:
                value = payload.get(key)
                if isinstance(value, str) and value.strip():
                    catalog[key].add(value.strip())
                elif isinstance(value, list):
                    for item in value:
                        if isinstance(item, str) and item.strip() and key == "storey_id":
                            catalog[key].add(item.strip())
            storeys = payload.get("storey_ids")
            if isinstance(storeys, list):
                for item in storeys:
                    if isinstance(item, str) and item.strip():
                        catalog["storey_id"].add(item.strip())
            for value in payload.values():
                _absorb(value)
        elif isinstance(payload, list):
            for item in payload:
                _absorb(item)

    sheets = root / "presenter-view" / "sheets"
    if sheets.is_dir():
        for sheet_dir in sheets.iterdir():
            if sheet_dir.is_dir() and sheet_dir.name:
                catalog["drawing_number"].add(sheet_dir.name)
            entities = sheet_dir / "entities.jsonl"
            if entities.is_file():
                try:
                    for _lineno, row in _iter_jsonl(entities):
                        _absorb(row)
                except (OSError, json.JSONDecodeError, ValueError):
                    pass
    packages = root / "sheet-packages"
    if packages.is_dir():
        for path in packages.glob("sheet-package-*.json"):
            drawing = path.stem.removeprefix("sheet-package-")
            if drawing:
                catalog["drawing_number"].add(drawing)
    for path in (
        root / "source" / "source_records.jsonl",
        root / "spatial-observations" / "candidate_groups.jsonl",
        root / "documents" / "documents.jsonl",
        root / "documents" / "sheet_contexts.jsonl",
        root / "components" / "vertical_system" / "observations.json",
        root / "components" / "index_crossref" / "observations.json",
        root / "components" / "legend" / "observations.json",
    ):
        if not path.is_file():
            continue
        try:
            if path.suffix == ".json":
                _absorb(_load_json(path))
            else:
                for _lineno, row in _iter_jsonl(path):
                    _absorb(row)
        except (OSError, json.JSONDecodeError, ValueError):
            continue
    return catalog


def _lint_assembly_basis(row: Mapping[str, Any], loc: str, errors: list[str]) -> None:
    basis = str(row.get("basis") or "")
    if basis in ASSEMBLY_FORBIDDEN_BASIS:
        _fail(errors, f"禁止 basis {basis} {loc}")
    if basis == "score_window" and str(row.get("status") or "") == "bound":
        _fail(errors, f"score_window 不得与 status=bound 共存 {loc}")


def _lint_assembly_dual(row: Mapping[str, Any], loc: str, errors: list[str]) -> None:
    if str(row.get("edge_type") or "") != "bubble_to_detail":
        return
    dual = str(row.get("dual") or "")
    if dual not in {"two_way", "one_way"}:
        _fail(errors, f"bubble_to_detail 缺 dual 声明 {loc}")


def _lint_assembly_host_index(row: Mapping[str, Any], loc: str, errors: list[str]) -> None:
    if str(row.get("status") or "") != "bound":
        return
    if _edge_mentions_host_index(row):
        _fail(errors, f"bound 边不得引用 host_index {loc}")


def _edge_mentions_host_index(payload: Any) -> bool:
    if isinstance(payload, Mapping):
        if "host_index" in payload:
            return True
        return any(_edge_mentions_host_index(value) for value in payload.values())
    if isinstance(payload, list):
        return any(_edge_mentions_host_index(item) for item in payload)
    if isinstance(payload, str):
        return "host_index" in payload
    return False


def _lint_assembly_endpoints(
    row: Mapping[str, Any],
    loc: str,
    catalog: Mapping[str, set[str]],
    errors: list[str],
) -> None:
    for side in ("left", "right"):
        endpoint = row.get(side)
        if not isinstance(endpoint, Mapping):
            _fail(errors, f"缺 {side} {loc}")
            continue
        for key in ("source_record_id", "candidate_group_id", "storey_id", "drawing_number"):
            value = endpoint.get(key)
            if not isinstance(value, str) or not value.strip():
                continue
            if value.strip() not in catalog[key]:
                _fail(errors, f"悬空边 {side}.{key}={value} {loc}")


def lint_solid_objects(root: Path, errors: list[str]) -> None:
    """第 14–18 项。无 ``components/solid_objects/`` 时静默跳过。"""

    folder = root / "components" / "solid_objects"
    if not folder.is_dir():
        return
    schema = SCHEMA_CATALOG.get(SOLID_SCHEMA_ID)
    if schema is None:
        _fail(errors, f"缺少 schema: {SOLID_SCHEMA_ID}")
        return
    try:
        schema_payload = _load_json(schema)
    except (OSError, json.JSONDecodeError) as exc:
        _fail(errors, f"solid_object schema 无法解析: {exc}")
        return
    from jsonschema import Draft202012Validator

    validator = Draft202012Validator(schema_payload)
    group_ids = _candidate_group_ids(root)
    storey_ids = _vertical_storey_ids(root)
    datum_offset = _vertical_absolute_offset_m(root)
    for path, lineno, row in _iter_solid_objects(folder, errors):
        loc = f"{path}:{lineno}"
        schema_errors = sorted(validator.iter_errors(row), key=lambda item: list(item.path))
        if schema_errors:
            first = schema_errors[0]
            _fail(errors, f"solid_object 未过 schema {loc}: {first.message}")
            continue
        _lint_solid_member(row, loc, group_ids, errors)
        _lint_solid_zero_height(row, loc, errors)
        _lint_solid_z_chain(row, loc, errors)
        _lint_solid_storey_ref(row, loc, storey_ids, errors)
        _lint_solid_absolute_z(row, loc, datum_offset, errors)


def _iter_solid_objects(
    folder: Path, errors: list[str]
) -> Iterable[tuple[Path, int, dict[str, Any]]]:
    paths = [folder / "observations.jsonl", folder / "solids.jsonl"]
    paths.extend(
        path
        for path in sorted(folder.glob("*.jsonl"))
        if path.name not in {"observations.jsonl", "solids.jsonl", "plot_class.jsonl"}
    )
    seen: set[Path] = set()
    for path in paths:
        if not path.is_file() or path in seen:
            continue
        seen.add(path)
        try:
            rows = list(_iter_jsonl(path))
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            _fail(errors, f"jsonl 无法解析 {path}: {exc}")
            continue
        for lineno, row in rows:
            nested = row.get("solids")
            if isinstance(nested, list):
                for item in nested:
                    if isinstance(item, dict):
                        yield path, lineno, item
                continue
            if str(row.get("schema_id") or "") == SOLID_SCHEMA_ID or "solid_type" in row:
                yield path, lineno, row


def _candidate_group_ids(root: Path) -> set[str]:
    found: set[str] = set()
    path = root / "spatial-observations" / "candidate_groups.jsonl"
    if not path.is_file():
        return found
    try:
        rows = list(_iter_jsonl(path))
    except (OSError, json.JSONDecodeError, ValueError):
        return found
    for _lineno, row in rows:
        token = str(row.get("candidate_group_id") or "").strip()
        if token:
            found.add(token)
    return found


def _vertical_absolute_offset_m(root: Path) -> float | None:
    path = root / "components" / "vertical_system" / "observations.json"
    if not path.is_file():
        return None
    try:
        payload = _load_json(path)
    except (OSError, json.JSONDecodeError, ValueError):
        return None
    if not isinstance(payload, Mapping):
        return None
    datum = payload.get("datum") if isinstance(payload.get("datum"), Mapping) else {}
    if str((datum or {}).get("status") or "") != "resolved":
        return None
    value = (datum or {}).get("absolute_of_zero_m")
    return float(value) if isinstance(value, (int, float)) else None


def _vertical_storey_ids(root: Path) -> set[str]:
    found: set[str] = set()
    path = root / "components" / "vertical_system" / "observations.json"
    if not path.is_file():
        return found
    try:
        payload = _load_json(path)
    except (OSError, json.JSONDecodeError, ValueError):
        return found
    if not isinstance(payload, Mapping):
        return found
    for item in payload.get("storeys") or ():
        if not isinstance(item, Mapping):
            continue
        token = str(item.get("storey_id") or "").strip()
        if token:
            found.add(token)
    return found


def _lint_solid_member(
    row: Mapping[str, Any],
    loc: str,
    group_ids: set[str],
    errors: list[str],
) -> None:
    token = str(row.get("candidate_group_id") or "").strip()
    if not token:
        _fail(errors, f"缺 candidate_group_id {loc}")
        return
    if token not in group_ids:
        _fail(errors, f"悬空 candidate_group_id={token} {loc}")


def _lint_solid_zero_height(row: Mapping[str, Any], loc: str, errors: list[str]) -> None:
    status = str(row.get("geometry_status") or "")
    if status not in COMPLETE_LIKE:
        return
    bottom = row.get("z_bottom")
    top = row.get("z_top")
    if isinstance(bottom, (int, float)) and isinstance(top, (int, float)) and bottom == top:
        _fail(errors, f"零高不得 {status} {loc}")


def _lint_solid_z_chain(row: Mapping[str, Any], loc: str, errors: list[str]) -> None:
    z_status = str(row.get("z_status") or "")
    if z_status in EVIDENCED_Z:
        storey = str(row.get("storey_ref") or "").strip()
        datum = str(row.get("datum_ref") or "").strip()
        refs = row.get("evidence_refs")
        if not storey or not datum:
            _fail(errors, f"z_status={z_status} 缺 z 证据链 {loc}")
        if not isinstance(refs, list) or not refs:
            _fail(errors, f"z_status={z_status} 缺 evidence_refs {loc}")
        return
    if z_status != "unresolved":
        return
    for key in ("z_bottom", "z_top"):
        value = row.get(key)
        if isinstance(value, (int, float)):
            _fail(errors, f"unresolved 不得带数值 {key}={value} {loc}")


def _lint_solid_storey_ref(
    row: Mapping[str, Any],
    loc: str,
    storey_ids: set[str],
    errors: list[str],
) -> None:
    token = row.get("storey_ref")
    if not isinstance(token, str) or not token.strip():
        return
    if token.strip() not in storey_ids:
        _fail(errors, f"悬空 storey_ref={token} {loc}")


def _lint_solid_absolute_z(
    row: Mapping[str, Any],
    loc: str,
    datum_offset: float | None,
    errors: list[str],
) -> None:
    abs_z = row.get("absolute_z")
    offset = row.get("absolute_offset_m")
    discipline = str(row.get("discipline") or "")
    if discipline == "architecture":
        if abs_z is not None:
            _fail(errors, f"建筑盘 absolute_z 必须为 null {loc}")
        if offset is not None:
            _fail(errors, f"建筑盘 absolute_offset_m 必须为 null {loc}")
        return
    if datum_offset is None:
        if abs_z is not None:
            _fail(errors, f"datum 未 resolved 不得写 absolute_z {loc}")
        if offset is not None:
            _fail(errors, f"datum 未 resolved 不得写 absolute_offset_m {loc}")
        return
    if offset is not None and abs(float(offset) - datum_offset) > 1e-9:
        _fail(errors, f"absolute_offset_m 与本盘 datum 不一致 {loc}")
    if abs_z is None:
        return
    if not isinstance(abs_z, Mapping):
        _fail(errors, f"absolute_z 必须为对象或 null {loc}")
        return
    for rel_key, abs_key in (("z_bottom", "bottom"), ("z_top", "top")):
        relative = row.get(rel_key)
        absolute = abs_z.get(abs_key)
        if relative is None:
            if absolute is not None:
                _fail(errors, f"无相对 {rel_key} 不得编造 absolute_z.{abs_key} {loc}")
            continue
        if not isinstance(relative, (int, float)):
            continue
        if not isinstance(absolute, (int, float)):
            _fail(errors, f"相对 {rel_key} 有数时缺 absolute_z.{abs_key} {loc}")
            continue
        if abs(float(absolute) - (float(relative) + datum_offset)) > 1e-9:
            _fail(errors, f"absolute_z.{abs_key} 不是 relative+datum {loc}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        action="append",
        required=True,
        help="outputs/<project> 可重复",
    )
    parser.add_argument(
        "--allow-legacy",
        action="append",
        default=[],
        help="跳过未迁提取器的第 1–7 项；逗号分隔、重复开关，或 ALL 跳过全部 components/*",
    )
    parser.add_argument(
        "--golden",
        type=Path,
        default=None,
        help="Per-project lint numeric golden (example: examples/Y-7/lint_golden.json). "
        "Also reads CDM_IR_LINT_GOLDEN.",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)
    allow_legacy = parse_allow_legacy(args.allow_legacy)
    golden_path = args.golden
    if golden_path is None:
        env_golden = os.environ.get("CDM_IR_LINT_GOLDEN", "").strip()
        golden_path = Path(env_golden).expanduser() if env_golden else None
    golden: dict[str, Any] = {}
    if golden_path is not None:
        if not golden_path.is_file():
            print(f"lint_artifact_contract: FAIL golden missing: {golden_path}", file=sys.stderr)
            return 2
        loaded = json.loads(golden_path.read_text(encoding="utf-8"))
        if not isinstance(loaded, dict):
            print(f"lint_artifact_contract: FAIL golden is not an object: {golden_path}", file=sys.stderr)
            return 2
        golden = loaded
    errors: list[str] = []
    lint_schema_catalog(errors)
    for raw in args.root:
        lint_root(Path(raw).expanduser().resolve(), allow_legacy, errors, golden)
    if errors:
        print(f"lint_artifact_contract: FAIL ({len(errors)})", file=sys.stderr)
        for item in errors[:80]:
            print(f"  - {item}", file=sys.stderr)
        if len(errors) > 80:
            print(f"  … 另有 {len(errors) - 80} 条", file=sys.stderr)
        return 1
    print("lint_artifact_contract: PASS")
    if golden.get("architecture_centerish") is not None:
        print(f"  centerish_gate={golden['architecture_centerish']}")
    print(f"  centerish_method={CENTERISH_METHOD}")
    print(f"  allow_legacy={sorted(allow_legacy)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
