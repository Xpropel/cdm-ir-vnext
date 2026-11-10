"""轴网与尺寸包互证：开间链对轴距，不回填轴位。

尺寸提取器已经把原生 DIMENSION / TCH 收成链。轴线提取器只消费这个包，
不再自己解码 TCH。对不上就如实 partial / unmatched，不改轴几何。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from cdm_ir.core.io import component_write_escape, write_json


SPACING_TOL_MM = 50.0
MIN_BAY_MM = 1500.0


def load_dimension_assembly(output_dir: str | Path | None) -> dict[str, Any] | None:
    if not output_dir:
        return None
    path = Path(output_dir).expanduser().resolve() / "assembly.json"
    if not path.is_file():
        return None
    payload = json.loads(path.read_text(encoding="utf-8"))
    return payload if isinstance(payload, dict) else None


def spacings_and_span(positions: Sequence[float]) -> tuple[list[float], float | None]:
    series = [float(value) for value in positions]
    if len(series) < 2:
        return [], None
    ordered = sorted(series)
    spacings = [ordered[index + 1] - ordered[index] for index in range(len(ordered) - 1)]
    return spacings, ordered[-1] - ordered[0]


def corroborate_with_dimension_assembly(
    numeric_positions: Sequence[float],
    letter_positions: Sequence[float],
    assembly: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """跨页开间链命中轴距或总宽，才算旁证。构件尺寸链不进。"""

    numeric_spacings, numeric_span = spacings_and_span(numeric_positions)
    letter_spacings, letter_span = spacings_and_span(letter_positions)
    measured = sorted({round(value, 3) for value in (*numeric_spacings, *letter_spacings)})
    empty = {
        "status": "not_available",
        "decoded_linear_count": 0,
        "matched_count": 0,
        "measured_spacings_mm": measured,
        "evidence_refs": [],
        "matched_chains": [],
        "basis": {
            "method": "dimension_assembly_bay_chains",
            "cross_validation": "bay_chain_values_match_axis_spacings_or_span",
        },
    }
    if not assembly or not assembly.get("chains"):
        return empty

    candidates = [chain for chain in assembly.get("chains") or [] if _is_bay_chain(chain)]
    matched: list[dict[str, Any]] = []
    covered_numeric = [False] * len(numeric_spacings)
    covered_letter = [False] * len(letter_spacings)
    for chain in candidates:
        family = "numeric" if str(chain.get("orientation") or "") == "h" else "letter"
        spacings = numeric_spacings if family == "numeric" else letter_spacings
        span = numeric_span if family == "numeric" else letter_span
        values = [float(value) for value in chain.get("values") or []]
        if not values:
            continue
        hits_parts = _consume_spacings(values, spacings)
        hits_span = span is not None and len(values) == 1 and abs(values[0] - span) <= SPACING_TOL_MM
        if not (hits_parts is not None or hits_span):
            continue
        if hits_parts is not None:
            flags = covered_numeric if family == "numeric" else covered_letter
            for index in hits_parts:
                if 0 <= index < len(flags):
                    flags[index] = True
        matched.append(
            {
                "signature": list(chain.get("signature") or []),
                "pages": list(chain.get("pages") or []),
                "page_count": chain.get("page_count") or 0,
                "status": chain.get("status"),
                "hit": "spacings" if hits_parts is not None else "span",
            }
        )

    expected = (1 if numeric_spacings else 0) + (1 if letter_spacings else 0)
    families_ok = 0
    if numeric_spacings and all(covered_numeric):
        families_ok += 1
    if letter_spacings and all(covered_letter):
        families_ok += 1
    cross_page = [item for item in matched if int(item.get("page_count") or 0) >= 2]
    if matched and families_ok == expected and expected and cross_page:
        status = "corroborated"
    elif matched:
        status = "partial"
    else:
        status = "unmatched"
    return {
        "status": status,
        "decoded_linear_count": len(candidates),
        "matched_count": len(matched),
        "measured_spacings_mm": measured,
        "evidence_refs": [
            f"dimension-chain:{'-'.join(str(part) for part in item['signature'])}"
            for item in matched
        ],
        "matched_chains": matched,
        "basis": {
            "method": "dimension_assembly_bay_chains",
            "cross_validation": "bay_chain_values_match_axis_spacings_or_span",
            "numeric_spacings_covered": all(covered_numeric) if numeric_spacings else None,
            "letter_spacings_covered": all(covered_letter) if letter_spacings else None,
        },
    }


def merge_dimension_corroboration(
    assembly_report: Mapping[str, Any] | None,
    tch_report: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """尺寸包优先，TCH 只作保底。顶栏字段保持 L3 旧契约。"""

    assembly = dict(assembly_report or {})
    tch = dict(tch_report or {})
    assembly_status = str(assembly.get("status") or "not_available")
    tch_status = str(tch.get("status") or "not_available")
    if assembly_status == "corroborated":
        primary = assembly
        method = "dimension_assembly_then_tch"
    elif tch_status == "corroborated":
        primary = tch
        method = "tch_dimension2_bitstream_decode"
    elif assembly_status == "partial":
        primary = assembly
        method = "dimension_assembly_then_tch"
    elif tch_status in {"partial", "unmatched"}:
        primary = tch
        method = "tch_dimension2_bitstream_decode"
    elif assembly:
        primary = assembly
        method = "dimension_assembly_bay_chains"
    else:
        primary = tch or {
            "status": "not_available",
            "decoded_linear_count": 0,
            "matched_count": 0,
            "evidence_refs": [],
        }
        method = "tch_dimension2_bitstream_decode"
    report = dict(primary)
    basis = dict(report.get("basis") or {})
    basis["method"] = method
    if assembly:
        basis["assembly_status"] = assembly_status
    if tch:
        basis["tch_status"] = tch_status
    report["basis"] = basis
    report["sources"] = {"assembly": assembly or None, "tch": tch or None}
    return report


def apply_dimension_corroboration(
    axis_assembly: dict[str, Any],
    dimension_assembly: Mapping[str, Any] | None,
) -> dict[str, Any]:
    consensus = axis_assembly.get("consensus") if isinstance(axis_assembly.get("consensus"), Mapping) else {}
    report = corroborate_with_dimension_assembly(
        list(consensus.get("reference_x") or []),
        list(consensus.get("reference_y") or []),
        dimension_assembly,
    )
    axis_assembly["dimension_corroboration"] = report
    return report


def persist_axis_dimension_corroboration(
    axis_dir: str | Path | None,
    dimension_assembly: Mapping[str, Any] | None,
    *,
    project_root: str | Path | None = None,
) -> dict[str, Any] | None:
    """尺寸提取器跑完后回写轴线包。不形成管线硬依赖。"""

    if not axis_dir or not dimension_assembly:
        return None
    target = Path(axis_dir).expanduser()
    skip = component_write_escape(target, project_root)
    if skip is not None:
        return skip
    root = target.resolve()
    assembly_path = root / "assembly.json"
    if not assembly_path.is_file():
        return None
    axis_assembly = json.loads(assembly_path.read_text(encoding="utf-8"))
    if not isinstance(axis_assembly, dict):
        return None
    report = apply_dimension_corroboration(axis_assembly, dimension_assembly)
    write_json(assembly_path, axis_assembly)
    manifest_path = root / "manifest.json"
    if manifest_path.is_file():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if isinstance(manifest, dict):
            summary = manifest.setdefault("summary", {})
            if isinstance(summary, dict):
                summary["dimension_corroboration"] = {
                    "status": report.get("status"),
                    "matched_count": report.get("matched_count"),
                    "source": (report.get("basis") or {}).get("method"),
                }
            write_json(manifest_path, manifest)
    return report


def _is_bay_chain(chain: Mapping[str, Any]) -> bool:
    values = [float(value) for value in chain.get("values") or []]
    if not values:
        return False
    usages = {item.get("usage") for item in chain.get("members") or [] if item.get("usage")}
    if "axis_bay" in usages:
        return True
    if usages and usages <= {"object_size", "offset", "detail_object_size", "elevation_chain"}:
        return False
    return all(value >= MIN_BAY_MM for value in values)


def _consume_spacings(
    values: Sequence[float],
    spacings: Sequence[float],
) -> list[int] | None:
    remaining = [(index, float(spacing)) for index, spacing in enumerate(spacings)]
    hits: list[int] = []
    for value in values:
        found = next(
            (
                slot
                for slot, (index, spacing) in enumerate(remaining)
                if abs(spacing - value) <= SPACING_TOL_MM
            ),
            None,
        )
        if found is None:
            return None
        index, _spacing = remaining.pop(found)
        hits.append(index)
    return hits
