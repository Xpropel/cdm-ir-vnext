"""Typed dimension records for structure 3D scenes."""

from __future__ import annotations

from typing import Iterable, Sequence

from cdm_ir.preview.shower3d_scene import ELEVATION_DIMENSION_KINDS, DimensionRecord


def dimension(
    kind: str,
    symbol: str,
    value: float | None,
    unit: str,
    *,
    status: str,
    evidence_refs: Iterable[str] = (),
    anchors: Sequence[Sequence[float]] = (),
    derivation: str,
) -> DimensionRecord:
    evidence = tuple(evidence_refs)
    minimum = 1 if kind in ELEVATION_DIMENSION_KINDS else 2
    if value is None:
        status = "unresolved"
        anchors = ()
    elif len(anchors) < minimum or not evidence:
        value = None
        status = "unresolved"
        anchors = ()
    return DimensionRecord(
        kind=kind,
        symbol=symbol,
        value=value,
        unit=unit,
        status=status,
        evidence_refs=evidence,
        anchors=tuple(tuple(float(item) for item in point) for point in anchors),
        derivation=derivation,
    )


def elevation_anchors(
    xy: Sequence[float] | None,
    z: float | None,
) -> tuple[tuple[float, ...], ...]:
    """One 3D elevation anchor. Unknown Z stays empty; never invent z=0."""

    if xy is None or z is None or len(xy) < 2:
        return ()
    return ((float(xy[0]), float(xy[1]), float(z)),)


__all__ = ["dimension", "elevation_anchors"]
