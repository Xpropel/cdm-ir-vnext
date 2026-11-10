"""Load optional project fields from an output root's workspace.json.

Drawing-set names belong in workspace data, not in this module.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from cdm_ir.dialects import REGISTRY, apply_dialect_id
from cdm_ir.pipeline.context import load_workspace_payload


def _optional_text(value: Any) -> str | None:
    text = str(value or "").strip()
    return text or None


def _sample_drawings(value: Any) -> dict[str, str] | None:
    if not isinstance(value, Mapping) or not value:
        return None
    mapped: dict[str, str] = {}
    for raw_key, raw_name in value.items():
        key = str(raw_key or "").strip()
        name = str(raw_name or "").strip()
        if key and name:
            mapped[key] = name
    return mapped or None


@dataclass(frozen=True)
class ProjectProfile:
    """Optional fields from workspace.json. Absent keys are None."""

    output_root: Path
    default_drawing_id: str | None = None
    default_region_id: str | None = None
    dialect_id: str | None = None
    sample_drawings: dict[str, str] | None = None
    disciplines: tuple[str, ...] = ()


def load_project_profile(output_root: str | Path) -> ProjectProfile:
    """Read a typed profile from ``output_root/workspace.json`` (or legacy manifest)."""

    destination = Path(output_root).expanduser().resolve()
    payload = load_workspace_payload(destination)
    disciplines = tuple(
        str(item).strip()
        for item in (payload.get("disciplines") or ())
        if str(item).strip()
    )
    profile = ProjectProfile(
        output_root=destination,
        default_drawing_id=_optional_text(payload.get("default_drawing_id")),
        default_region_id=_optional_text(payload.get("default_region_id")),
        dialect_id=_optional_text(payload.get("dialect_id")),
        sample_drawings=_sample_drawings(payload.get("sample_drawings")),
        disciplines=disciplines,
    )
    if profile.dialect_id and profile.dialect_id in REGISTRY:
        apply_dialect_id(profile.dialect_id)
    return profile
