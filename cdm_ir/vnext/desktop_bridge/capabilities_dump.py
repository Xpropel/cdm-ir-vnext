"""Project the Python capability catalog onto the dsh dump fixture.

The dump is the cad-tools fallback when HTTP ``GET /api/v1/capabilities`` is
unavailable. Rows use the same field sources as the live catalog
(``capability_rows``): disposition, l2 hints, timeout, and first-wave
concurrency. The on-disk shape is the existing fixture projection, not the
full HTTP row.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from cdm_ir.capabilities.concurrency import suggested_concurrency
from cdm_ir.kernel.contracts import RecordScope
from cdm_ir.vnext.desktop_bridge.sessions import capability_disposition, load_l2_hint
from cdm_ir.vnext.ports import build_capability_registry

DUMP_FIELDS = (
    "capability_id",
    "purpose",
    "enabled",
    "disposition",
    "input_schema",
    "output_schema",
    "l2_hint",
    "timeout_seconds",
    "read_only",
    "concurrency_safe",
    "idempotent",
    "concurrency",
)

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_DUMP_PATH = REPO_ROOT / "desktop" / "dsh" / "fixtures" / "capabilities.dump.json"
EXPORT_COMMAND = "python3 desktop/dsh/scripts/export-capabilities-dump.py"
REGENERATE_HINT = (
    "Regenerate the fixture from the Python catalog:\n"
    f"  {EXPORT_COMMAND}"
)


def authoritative_registry() -> Any:
    """Catalog used for the dump: same IDs as HTTP, view tools bound (enabled)."""

    return build_capability_registry(
        None,
        view_service=object(),
        view_scope=RecordScope(project_ref="project:dump"),
    )


def http_capability_row(registry: Any, spec: Any) -> dict[str, Any]:
    """One live ``/api/v1/capabilities`` row (full HTTP shape)."""

    capability_id = spec.capability_id
    mode = suggested_concurrency(spec)
    return {
        "id": capability_id,
        "capability_id": capability_id,
        "version": spec.version,
        "category": spec.category,
        "read_only": spec.read_only,
        "idempotent": spec.idempotent,
        "deterministic": spec.deterministic,
        "risk": spec.risk,
        "risk_class": spec.risk,
        "purpose": spec.purpose,
        "enabled": registry.is_enabled(capability_id),
        "disposition": capability_disposition(registry, capability_id),
        "input_schema": dict(spec.input_schema),
        "output_schema": dict(spec.output_schema),
        "l2_hint": load_l2_hint(capability_id),
        "timeout_seconds": spec.timeout_seconds,
        "concurrency": mode,
        "concurrency_safe": mode == "parallel",
    }


def http_capability_rows(registry: Any) -> list[dict[str, Any]]:
    return [http_capability_row(registry, spec) for spec in registry.catalog()]


def dump_row_from_spec(registry: Any, spec: Any) -> dict[str, Any]:
    full = http_capability_row(registry, spec)
    return {key: full[key] for key in DUMP_FIELDS}


def catalog_dump_rows(registry: Any | None = None) -> list[dict[str, Any]]:
    bound = authoritative_registry() if registry is None else registry
    rows = [dump_row_from_spec(bound, spec) for spec in bound.catalog()]
    rows.sort(key=lambda row: str(row["capability_id"]))
    return rows


def llm_exposed_ids(rows: Iterable[Mapping[str, Any]]) -> set[str]:
    return {
        str(row["capability_id"])
        for row in rows
        if str(row.get("capability_id") or "") and str(row.get("disposition") or "") == "llm"
    }


def render_capabilities_dump(rows: list[dict[str, Any]] | None = None) -> str:
    payload = {"result": catalog_dump_rows() if rows is None else rows}
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def write_capabilities_dump(path: Path | None = None) -> Path:
    target = DEFAULT_DUMP_PATH if path is None else Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render_capabilities_dump(), encoding="utf-8")
    return target


def fixture_drift_message(*, fixture_llm: set[str], catalog_llm: set[str]) -> str:
    missing = sorted(catalog_llm - fixture_llm)
    extra = sorted(fixture_llm - catalog_llm)
    lines = [
        "desktop/dsh/fixtures/capabilities.dump.json drifted from the Python catalog LLM surface.",
        f"  fixture_llm={len(fixture_llm)} catalog_llm={len(catalog_llm)}",
    ]
    if missing:
        lines.append("  missing from fixture: " + ", ".join(missing))
    if extra:
        lines.append("  extra in fixture: " + ", ".join(extra))
    lines.append(REGENERATE_HINT)
    return "\n".join(lines)
