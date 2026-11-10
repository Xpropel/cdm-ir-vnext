"""Central extractor registry: manifests, discovery, frozen filter."""

from importlib import import_module

_LAZY = {
    "CANDIDATE_KIND_TO_EXTRACTOR": (".manifests", "CANDIDATE_KIND_TO_EXTRACTOR"),
    "EMBEDDED_PIPELINE_IDS": (".manifests", "EMBEDDED_PIPELINE_IDS"),
    "EXTRACTOR_OVERLAY_ROLES": (".manifests", "EXTRACTOR_OVERLAY_ROLES"),
    "ExtractorManifest": (".manifests", "ExtractorManifest"),
    "IDENTITY_OVERLAY_IDS": (".manifests", "IDENTITY_OVERLAY_IDS"),
    "normalize_manifest": (".manifests", "normalize_manifest"),
    "unknown_consumes": (".manifests", "unknown_consumes"),
    "EXTRACTORS": (".registry", "EXTRACTORS"),
    "ExtractorRegistryError": (".registry", "ExtractorRegistryError"),
    "IdentityRun": (".registry", "IdentityRun"),
    "active_extractors": (".registry", "active_extractors"),
    "all_extractor_ids": (".registry", "all_extractor_ids"),
    "embedded_pipeline_manifests": (".registry", "embedded_pipeline_manifests"),
    "get_manifest": (".registry", "get_manifest"),
    "has_identity_extractors": (".registry", "has_identity_extractors"),
    "identity_extractors": (".registry", "identity_extractors"),
    "identity_runs_for": (".registry", "identity_runs_for"),
    "is_frozen_extractor": (".registry", "is_frozen_extractor"),
    "overlay_fallback_ids": (".registry", "overlay_fallback_ids"),
    "project_candidates_by_extractor": (".registry", "project_candidates_by_extractor"),
    "topological_order": (".registry", "topological_order"),
    "unknown_consumes_for": (".registry", "unknown_consumes_for"),
    "validate_registry": (".registry", "validate_registry"),
    "write_extractor_projection": (".registry", "write_extractor_projection"),
}

__all__ = list(_LAZY)


def __getattr__(name: str):
    spec = _LAZY.get(name)
    if spec is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr = spec
    return getattr(import_module(module_name, __name__), attr)
