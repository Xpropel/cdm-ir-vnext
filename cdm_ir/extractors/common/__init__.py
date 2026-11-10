"""Common-layer extractors: GB drawing grammar, not a discipline dialect."""

from importlib import import_module

_LAZY_ATTRS = {
    "INDEX_BUBBLE_MANIFEST": (".index_bubble", "MANIFEST"),
    "INDEX_CROSSREF_MANIFEST": (".index_crossref", "MANIFEST"),
    "LEGEND_MANIFEST": (".legend", "MANIFEST"),
    "LEVEL_ELEVATION_MANIFEST": (".level_elevation", "MANIFEST"),
    "STOREY_HEIGHT_MANIFEST": (".storey_height", "MANIFEST"),
    "VERTICAL_SYSTEM_MANIFEST": (".vertical_system", "MANIFEST"),
    "collect_index_crossref": (".index_crossref", "collect_index_crossref"),
    "collect_legend": (".legend", "collect_legend"),
    "collect_storey_height_schedule": (".storey_height", "collect_storey_height_schedule"),
    "collect_vertical_system": (".vertical_system", "collect_vertical_system"),
    "identify_index_bubbles": (".index_bubble", "identify_index_bubbles"),
    "resolve_level_elevations": (".level_elevation", "resolve_level_elevations"),
    "run_project_index_bubble": (".index_bubble", "run_project_index_bubble"),
    "run_project_index_crossref": (".index_crossref", "run_project_index_crossref"),
    "run_project_legend": (".legend", "run_project_legend"),
    "run_project_vertical_system": (".vertical_system", "run_project_vertical_system"),
    "text_sits_in_bubble": (".index_bubble", "text_sits_in_bubble"),
}

__all__ = [
    "COMMON_EMBEDDED_MANIFESTS",
    "INDEX_BUBBLE_MANIFEST",
    "INDEX_CROSSREF_MANIFEST",
    "LEGEND_MANIFEST",
    "LEVEL_ELEVATION_MANIFEST",
    "STOREY_HEIGHT_MANIFEST",
    "VERTICAL_SYSTEM_MANIFEST",
    "collect_index_crossref",
    "collect_legend",
    "collect_storey_height_schedule",
    "collect_vertical_system",
    "identify_index_bubbles",
    "resolve_level_elevations",
    "run_project_index_bubble",
    "run_project_index_crossref",
    "run_project_legend",
    "run_project_vertical_system",
    "text_sits_in_bubble",
]


def __getattr__(name: str):
    if name == "COMMON_EMBEDDED_MANIFESTS":
        return (
            __getattr__("INDEX_BUBBLE_MANIFEST"),
            __getattr__("INDEX_CROSSREF_MANIFEST"),
            __getattr__("LEGEND_MANIFEST"),
            __getattr__("STOREY_HEIGHT_MANIFEST"),
            __getattr__("LEVEL_ELEVATION_MANIFEST"),
            __getattr__("VERTICAL_SYSTEM_MANIFEST"),
        )
    spec = _LAZY_ATTRS.get(name)
    if spec is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr = spec
    return getattr(import_module(module_name, __name__), attr)
