"""Structure-only 3D_Shower adapters; no extractor is re-run here."""

from __future__ import annotations

from cdm_ir.disciplines.structure.shower3d.beam import BeamSceneAdapter
from cdm_ir.disciplines.structure.shower3d.column import ColumnSceneAdapter
from cdm_ir.disciplines.structure.shower3d.slab import SlabSceneAdapter


ADAPTERS = (BeamSceneAdapter(), SlabSceneAdapter(), ColumnSceneAdapter())


def register_adapters(registry) -> None:
    for adapter in ADAPTERS:
        registry.register(adapter)


__all__ = [
    "ADAPTERS",
    "BeamSceneAdapter",
    "ColumnSceneAdapter",
    "SlabSceneAdapter",
    "register_adapters",
]
