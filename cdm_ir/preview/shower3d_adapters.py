"""3D_Shower adapter protocol and registry.

The registry is deliberately independent from discipline extractors.  Discipline
packages may register adapters, but absence of an optional adapter module is a
normal, inspectable state rather than an import-time failure.
"""

from __future__ import annotations

import importlib
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Iterable, Mapping, Protocol, runtime_checkable

if TYPE_CHECKING:
    from cdm_ir.preview.shower3d_scene import OmissionRecord, SceneObject, SceneRequest


DEFAULT_EXTRACTOR_BY_SOLID_TYPE = MappingProxyType(
    {
        "wall_leaf": "wall_leaf_extractor",
        "door_void": "door_extractor",
        "window_void": "window_extractor",
        "opening_void": "opening_symbol_extractor",
        "column": "column_extractor",
        "beam": "beam_extractor",
        "slab": "slab_extractor",
    }
)

OPTIONAL_ADAPTER_MODULES = (
    "cdm_ir.disciplines.architecture.shower3d",
    "cdm_ir.disciplines.structure.shower3d",
    "cdm_ir.preview.shower3d_architecture",
    "cdm_ir.preview.shower3d_structure",
    "cdm_ir.preview.shower3d_adapters_architecture",
    "cdm_ir.preview.shower3d_adapters_structure",
)


@dataclass(frozen=True, slots=True)
class AdapterInput:
    """One formal solid plus the exact records explicitly joined to it."""

    project_ref: str
    solid: Mapping[str, Any]
    candidate: Mapping[str, Any] | None = None
    building_objects: tuple[Mapping[str, Any], ...] = ()
    bindings: tuple[Mapping[str, Any], ...] = ()
    vertical_system: Mapping[str, Any] | None = None
    request: SceneRequest | None = None
    display_clip_z_range_m: tuple[float, float] | None = None

    @property
    def solid_type(self) -> str:
        return str(self.solid.get("solid_type") or "")

    @property
    def extractor_id(self) -> str | None:
        return DEFAULT_EXTRACTOR_BY_SOLID_TYPE.get(self.solid_type)


@runtime_checkable
class SceneAdapter(Protocol):
    """Protocol implemented by architecture/structure presentation adapters.

    Implementations declare either singular ``extractor_id``/``solid_type``
    attributes or plural ``extractor_ids``/``solid_types`` attributes.
    """

    def adapt(self, source: AdapterInput) -> SceneObject | None:
        ...


class AdapterRegistrationError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class AdaptationResult:
    objects: tuple[SceneObject, ...]
    omissions: tuple[OmissionRecord, ...]


class AdapterRegistry:
    """Exact ``(extractor_id, solid_type)`` registry; no heuristic fallback."""

    def __init__(self) -> None:
        self._by_key: dict[tuple[str, str], SceneAdapter] = {}
        self._optional_modules: dict[str, str] = {}

    def register(self, adapter: SceneAdapter, *, replace: bool = False) -> None:
        extractor_ids = _tokens(
            getattr(adapter, "extractor_ids", None),
            getattr(adapter, "extractor_id", None),
        )
        solid_types = _tokens(
            getattr(adapter, "solid_types", None),
            getattr(adapter, "solid_type", None),
        )
        if not extractor_ids or not solid_types:
            raise AdapterRegistrationError(
                "adapter must declare extractor_id(s) and solid_type(s)"
            )
        for extractor_id in extractor_ids:
            for solid_type in solid_types:
                key = (extractor_id, solid_type)
                if key in self._by_key and not replace:
                    raise AdapterRegistrationError(
                        f"adapter already registered for {extractor_id}/{solid_type}"
                    )
                self._by_key[key] = adapter

    def get(self, extractor_id: str, solid_type: str) -> SceneAdapter | None:
        return self._by_key.get((str(extractor_id or ""), str(solid_type or "")))

    def adapt(self, source: AdapterInput) -> SceneObject | None:
        extractor_id = source.extractor_id
        if not extractor_id:
            return None
        adapter = self.get(extractor_id, source.solid_type)
        return None if adapter is None else adapter.adapt(source)

    def registered_keys(self) -> tuple[tuple[str, str], ...]:
        return tuple(sorted(self._by_key))

    def optional_modules(self) -> Mapping[str, str]:
        return MappingProxyType(dict(self._optional_modules))

    def load_optional(self, module_names: Iterable[str] = OPTIONAL_ADAPTER_MODULES) -> None:
        """Load adapters without hiding errors inside an installed module."""

        for module_name in module_names:
            if module_name in self._optional_modules:
                continue
            try:
                module = importlib.import_module(module_name)
            except ModuleNotFoundError as error:
                if error.name != module_name:
                    raise
                self._optional_modules[module_name] = "not_installed"
                continue
            hook = getattr(module, "register_adapters", None)
            if callable(hook):
                hook(self)
                self._optional_modules[module_name] = "registered"
                continue
            adapters = getattr(module, "ADAPTERS", ())
            for adapter in adapters:
                self.register(adapter)
            self._optional_modules[module_name] = (
                "registered" if adapters else "no_adapters"
            )


def default_registry() -> AdapterRegistry:
    registry = AdapterRegistry()
    registry.load_optional()
    return registry


def adapt_inputs(
    sources: Iterable[AdapterInput],
    registry: AdapterRegistry | None = None,
) -> AdaptationResult:
    """Adapt exact solid inputs and ledger unsupported/deferred rows.

    Adapter exceptions are intentionally not swallowed: an implementation bug
    is different from a formally unavailable adapter or a legal decline.
    """

    from cdm_ir.preview.shower3d_scene import OmissionRecord

    active = registry or default_registry()
    objects = []
    omissions = []
    for source in sources:
        solid_id = str(source.solid.get("solid_id") or "") or None
        extractor_id = source.extractor_id
        if extractor_id is None:
            omissions.append(
                OmissionRecord(
                    reason="unsupported_solid_type",
                    project_ref=source.project_ref,
                    namespace="solid_id" if solid_id else None,
                    object_ref=solid_id,
                    detail=f"no extractor mapping for solid_type={source.solid_type!r}",
                )
            )
            continue
        adapter = active.get(extractor_id, source.solid_type)
        if adapter is None:
            omissions.append(
                OmissionRecord(
                    reason="adapter_unavailable",
                    project_ref=source.project_ref,
                    namespace="solid_id" if solid_id else None,
                    object_ref=solid_id,
                    detail=f"missing adapter for {extractor_id}/{source.solid_type}",
                )
            )
            continue
        scene_object = adapter.adapt(source)
        if scene_object is None:
            omissions.append(
                OmissionRecord(
                    reason="adapter_declined",
                    project_ref=source.project_ref,
                    namespace="solid_id" if solid_id else None,
                    object_ref=solid_id,
                    detail=f"adapter declined {extractor_id}/{source.solid_type}",
                )
            )
            continue
        if scene_object.project_ref != source.project_ref:
            raise ValueError("adapter changed project_ref")
        if solid_id is not None and scene_object.solid_id != solid_id:
            raise ValueError("adapter changed exact solid_id")
        objects.append(scene_object)
    return AdaptationResult(
        objects=tuple(sorted(objects, key=lambda item: item.scene_object_id)),
        omissions=tuple(
            sorted(
                omissions,
                key=lambda item: (
                    item.project_ref or "",
                    item.object_ref or "",
                    item.reason,
                ),
            )
        ),
    )


def _tokens(plural: Any, singular: Any) -> tuple[str, ...]:
    raw = plural if plural is not None else (() if singular is None else (singular,))
    if isinstance(raw, str):
        raw = (raw,)
    return tuple(sorted({str(item).strip() for item in raw if str(item).strip()}))


__all__ = [
    "AdapterInput",
    "AdaptationResult",
    "AdapterRegistrationError",
    "AdapterRegistry",
    "DEFAULT_EXTRACTOR_BY_SOLID_TYPE",
    "OPTIONAL_ADAPTER_MODULES",
    "SceneAdapter",
    "adapt_inputs",
    "default_registry",
]
