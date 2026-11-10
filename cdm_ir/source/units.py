"""DWG native unit and coordinate-frame helpers."""

from __future__ import annotations

import math
from typing import Any, Dict, Mapping, Optional, Tuple

from .models import CoordinateFrame


DWG_UNITS: Dict[int, Tuple[str, Optional[float]]] = {
    0: ("unitless", None),
    1: ("inch", 0.0254),
    2: ("foot", 0.3048),
    3: ("mile", 1609.344),
    4: ("millimeter", 0.001),
    5: ("centimeter", 0.01),
    6: ("meter", 1.0),
    7: ("kilometer", 1000.0),
    8: ("microinch", 0.0000000254),
    9: ("mil", 0.0000254),
    10: ("yard", 0.9144),
    11: ("angstrom", 0.0000000001),
    12: ("nanometer", 0.000000001),
    13: ("micrometer", 0.000001),
    14: ("decimeter", 0.1),
    15: ("decameter", 10.0),
    16: ("hectometer", 100.0),
    17: ("gigameter", 1000000000.0),
    18: ("astronomical_unit", 149597870700.0),
    19: ("light_year", 9460730472580800.0),
    20: ("parsec", 30856775814913673.0),
}

RESOLVED_UNIT_STATUSES = frozenset({"declared", "resolved_from_evidence"})

_UNIT_NAME_ALIASES = {
    "in": "inch",
    "inches": "inch",
    "ft": "foot",
    "feet": "foot",
    "mm": "millimeter",
    "millimetre": "millimeter",
    "millimetres": "millimeter",
    "millimeters": "millimeter",
    "cm": "centimeter",
    "centimetre": "centimeter",
    "centimetres": "centimeter",
    "centimeters": "centimeter",
    "m": "meter",
    "metre": "meter",
    "metres": "meter",
    "meters": "meter",
}

_UNIT_SCALE_BY_NAME = {
    name: scale
    for name, scale in DWG_UNITS.values()
    if scale is not None
}


def canonical_unit_name(value: Any) -> str | None:
    """Return the shared DWG unit name without inventing a missing unit."""

    text = str(value or "").strip().lower()
    if not text:
        return None
    canonical = _UNIT_NAME_ALIASES.get(text, text)
    if canonical == "unitless" or canonical in _UNIT_SCALE_BY_NAME:
        return canonical
    return None


def unit_scale_to_meters(value: Any) -> float | None:
    """Resolve a declared unit name using the same table as L1 ingestion."""

    name = canonical_unit_name(value)
    return _UNIT_SCALE_BY_NAME.get(name or "")


def normalise_unit_context(value: Mapping[str, Any] | None) -> dict[str, Any]:
    """Normalise coordinate-unit metadata while keeping unresolved states closed.

    A recognised explicit unit name or positive explicit scale is a declaration.
    ``unitless``/``unknown_code``/``unresolved`` never acquire a numeric scale.
    """

    source = value if isinstance(value, Mapping) else {}
    name = canonical_unit_name(
        source.get("name")
        or source.get("unit_name")
        or source.get("length_unit")
        or source.get("source_length_unit")
    )
    raw_status = str(
        source.get("status")
        or source.get("unit_status")
        or source.get("coordinate_unit_status")
        or source.get("source_unit_status")
        or ""
    ).strip()
    status = (
        "unitless"
        if raw_status == "dwg_insunits_is_unitless"
        else raw_status
    )
    raw_scale = source.get("scale_to_meters")
    if raw_scale is None:
        raw_scale = source.get("unit_scale_to_meters")
    try:
        explicit_scale = float(raw_scale) if raw_scale is not None else None
    except (TypeError, ValueError):
        explicit_scale = None
    if explicit_scale is not None and (
        not math.isfinite(explicit_scale) or explicit_scale <= 0.0
    ):
        explicit_scale = None
    named_scale = unit_scale_to_meters(name)
    if not status:
        status = "declared" if explicit_scale is not None or named_scale is not None else "unresolved"
    if name == "unitless":
        status = "unitless"
    scale = explicit_scale if explicit_scale is not None else named_scale
    if status not in RESOLVED_UNIT_STATUSES:
        scale = None
    return {
        "name": name,
        "status": status,
        "scale_to_meters": scale,
        "basis": str(source.get("basis") or source.get("unit_resolution_basis") or "")
        or None,
    }


def resolved_unit_scale(value: Mapping[str, Any] | None) -> float | None:
    return normalise_unit_context(value).get("scale_to_meters")


def millimeters_to_native(
    value_mm: float,
    units: Mapping[str, Any] | None,
) -> float | None:
    scale = resolved_unit_scale(units)
    return float(value_mm) * 0.001 / scale if scale is not None else None


def native_to_millimeters(
    value: float,
    units: Mapping[str, Any] | None,
) -> float | None:
    scale = resolved_unit_scale(units)
    return float(value) * scale * 1000.0 if scale is not None else None


def make_coordinate_frame(
    *,
    source_sha256: str,
    artifact_revision_id: str,
    unit_code: int,
    measurement_system: Optional[int],
) -> CoordinateFrame:
    unit_name, scale = DWG_UNITS.get(unit_code, ("unknown", None))
    if unit_code == 0:
        unit_status = "unitless"
    elif unit_code in DWG_UNITS:
        unit_status = "declared"
    else:
        unit_status = "unknown_code"
    measurement_name = {0: "imperial_templates", 1: "metric_templates"}.get(
        measurement_system
    )
    return CoordinateFrame(
        coordinate_frame_id="coordinate-frame:dwg-native:" + source_sha256[:24],
        artifact_revision_id=artifact_revision_id,
        frame_kind="dwg_native_wcs",
        origin=[0.0, 0.0, 0.0],
        x_axis=[1.0, 0.0, 0.0],
        y_axis=[0.0, 1.0, 0.0],
        z_axis=[0.0, 0.0, 1.0],
        unit_code=unit_code,
        unit_name=unit_name,
        unit_status=unit_status,
        unit_scale_to_meters=scale,
        measurement_system=measurement_name,
    )
