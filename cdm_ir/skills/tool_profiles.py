"""Fail-closed ToolProfile authorization for LLM-visible capabilities.

Profiles contain versioned selectors, but selectors never cross the Harness
boundary.  They are resolved against one concrete catalog into an explicit,
hash-bound permission header before tool definitions are projected.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from importlib.resources import files
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from cdm_ir.kernel import canonical_hash, normalize_refs


ACCESS_CLASSES = frozenset(("read", "workspace_draft", "preview_request"))
SCOPE_FIELDS = frozenset(
    (
        "project_ref",
        "drawing_ref",
        "sheet_ref",
        "region_ref",
        "building_ref",
        "storey_ref",
        "discipline",
    )
)
CATALOG_DISPOSITIONS = frozenset(("admin", "internal"))
_ID = r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+"
_EXACT_SELECTOR = re.compile(rf"^(?P<id>{_ID})@(?P<major>[1-9][0-9]*)$")
_PATTERN_SELECTOR = re.compile(
    rf"^(?P<prefix>{_ID})\.v(?P<major>[1-9][0-9]*)\.\*$"
)
_SEMVER = re.compile(r"^(?P<major>0|[1-9][0-9]*)(?:\.[0-9]+){0,2}(?:[-+].*)?$")
_FORBIDDEN_SEGMENTS = frozenset(
    ("commit", "shell", "exec", "python", "filesystem", "file", "terminal", "subprocess")
)


def _closed(value: Mapping[str, Any], expected: set[str], name: str) -> dict[str, Any]:
    raw = dict(value)
    missing = expected - set(raw)
    extra = set(raw) - expected
    if missing or extra:
        raise ValueError(f"{name} has missing={sorted(missing)} extra={sorted(extra)}")
    return raw


def _major(version: str) -> int:
    match = _SEMVER.fullmatch(str(version))
    if match is None:
        raise ValueError(f"capability version is not SemVer-compatible: {version!r}")
    return int(match.group("major"))


def _forbidden(capability_id: str) -> bool:
    return bool(set(capability_id.split(".")).intersection(_FORBIDDEN_SEGMENTS))


@dataclass(frozen=True, slots=True)
class CapabilitySelector:
    selector: str
    max_matches: int

    def __post_init__(self) -> None:
        if self.max_matches <= 0:
            raise ValueError("CapabilitySelector.max_matches must be positive")
        exact = _EXACT_SELECTOR.fullmatch(self.selector)
        pattern = _PATTERN_SELECTOR.fullmatch(self.selector)
        if exact is None and pattern is None:
            raise ValueError(
                "selector must be '<capability.id>@<major>' or "
                "'<versioned.namespace>.v<major>.*'"
            )
        if exact is not None and self.max_matches != 1:
            raise ValueError("an exact selector must have max_matches=1")
        identity = (exact or pattern).group("id" if exact else "prefix")
        if _forbidden(identity):
            raise PermissionError(f"forbidden capability namespace: {identity}")

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "CapabilitySelector":
        return cls(**_closed(value, {"selector", "max_matches"}, "CapabilitySelector"))

    def to_dict(self) -> dict[str, Any]:
        return {"selector": self.selector, "max_matches": self.max_matches}

    def matches(self, capability_id: str, version: str) -> bool:
        exact = _EXACT_SELECTOR.fullmatch(self.selector)
        if exact is not None:
            return (
                capability_id == exact.group("id")
                and _major(version) == int(exact.group("major"))
            )
        pattern = _PATTERN_SELECTOR.fullmatch(self.selector)
        assert pattern is not None
        return (
            capability_id.startswith(pattern.group("prefix") + ".")
            and _major(version) == int(pattern.group("major"))
        )


@dataclass(frozen=True, slots=True)
class ToolProfile:
    profile_id: str
    version: str
    task_family: str
    selectors: tuple[CapabilitySelector, ...]
    required_evidence: tuple[str, ...]
    scopes: tuple[str, ...]
    access_classes: tuple[str, ...]
    max_result_items: int
    max_result_bytes: int
    required_validators: tuple[str, ...]
    allow_workspace_drafts: bool
    preview_only: bool

    def __post_init__(self) -> None:
        if not all(str(value).strip() for value in (self.profile_id, self.version, self.task_family)):
            raise ValueError("profile id, version, and task family are required")
        if _major(self.version) < 1:
            raise ValueError("ToolProfile version must have a positive major version")
        if not self.selectors:
            raise ValueError("ToolProfile requires at least one capability selector")
        selector_names = [item.selector for item in self.selectors]
        if len(selector_names) != len(set(selector_names)):
            raise ValueError("ToolProfile selectors must be unique")
        for name in ("required_evidence", "scopes", "access_classes", "required_validators"):
            object.__setattr__(self, name, normalize_refs(getattr(self, name)))
        unknown_scopes = set(self.scopes) - SCOPE_FIELDS
        if unknown_scopes:
            raise ValueError(f"unknown ToolProfile scopes: {sorted(unknown_scopes)}")
        unknown_access = set(self.access_classes) - ACCESS_CLASSES
        if unknown_access:
            raise ValueError(f"unknown ToolProfile access classes: {sorted(unknown_access)}")
        if self.max_result_items <= 0 or self.max_result_bytes <= 0:
            raise ValueError("ToolProfile result limits must be positive")
        if self.allow_workspace_drafts != ("workspace_draft" in self.access_classes):
            raise ValueError("workspace draft flag must agree with access_classes")
        if self.preview_only and "workspace_draft" in self.access_classes:
            raise ValueError("preview-only profiles cannot create Workspace drafts")

    @property
    def ref(self) -> str:
        return f"tool-profile:{self.profile_id}@{self.version}"

    @property
    def content_hash(self) -> str:
        return canonical_hash(self.to_dict())

    def to_dict(self) -> dict[str, Any]:
        return {
            "profile_id": self.profile_id,
            "version": self.version,
            "task_family": self.task_family,
            "selectors": [item.to_dict() for item in self.selectors],
            "required_evidence": list(self.required_evidence),
            "scopes": list(self.scopes),
            "access_classes": list(self.access_classes),
            "max_result_items": self.max_result_items,
            "max_result_bytes": self.max_result_bytes,
            "required_validators": list(self.required_validators),
            "allow_workspace_drafts": self.allow_workspace_drafts,
            "preview_only": self.preview_only,
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "ToolProfile":
        raw = _closed(
            value,
            {
                "profile_id", "version", "task_family", "selectors", "required_evidence",
                "scopes", "access_classes", "max_result_items", "max_result_bytes",
                "required_validators", "allow_workspace_drafts", "preview_only",
            },
            "ToolProfile",
        )
        raw["selectors"] = tuple(CapabilitySelector.from_dict(item) for item in raw["selectors"])
        for name in ("required_evidence", "scopes", "access_classes", "required_validators"):
            raw[name] = tuple(raw[name])
        return cls(**raw)


@dataclass(frozen=True, slots=True)
class CatalogCapability:
    capability_id: str
    version: str
    category: str
    read_only: bool
    purpose: str
    input_schema: Mapping[str, Any]

    def __post_init__(self) -> None:
        if _EXACT_SELECTOR.fullmatch(f"{self.capability_id}@1") is None:
            raise ValueError(f"invalid capability id: {self.capability_id!r}")
        _major(self.version)
        if _forbidden(self.capability_id):
            raise PermissionError(f"forbidden LLM-visible capability: {self.capability_id}")
        if not isinstance(self.input_schema, Mapping):
            raise TypeError("capability input_schema must be a mapping")
        object.__setattr__(self, "input_schema", dict(self.input_schema))

    @property
    def ref(self) -> str:
        return f"{self.capability_id}@{self.version}"

    @classmethod
    def from_spec(cls, spec: Any) -> "CatalogCapability":
        return cls(
            capability_id=str(spec.capability_id),
            version=str(spec.version),
            category=str(spec.category),
            read_only=bool(spec.read_only),
            purpose=str(spec.purpose),
            input_schema=dict(spec.input_schema),
        )


@dataclass(frozen=True, slots=True)
class EffectiveToolAuthorization:
    profile_refs: tuple[str, ...]
    capability_refs: tuple[str, ...]
    required_evidence: tuple[str, ...]
    scopes: tuple[str, ...]
    access_classes: tuple[str, ...]
    max_result_items: int
    max_result_bytes: int
    required_validators: tuple[str, ...]
    allow_workspace_drafts: bool
    preview_only: bool
    permission_header_hash: str

    def header(self, *, include_hash: bool = True) -> dict[str, Any]:
        value = {
            "profile_refs": list(self.profile_refs),
            "capability_refs": list(self.capability_refs),
            "required_evidence": list(self.required_evidence),
            "scopes": list(self.scopes),
            "access_classes": list(self.access_classes),
            "max_result_items": self.max_result_items,
            "max_result_bytes": self.max_result_bytes,
            "required_validators": list(self.required_validators),
            "allow_workspace_drafts": self.allow_workspace_drafts,
            "preview_only": self.preview_only,
        }
        if include_hash:
            value["permission_header_hash"] = self.permission_header_hash
        return value


def catalog_entries(catalog: Any) -> tuple[CatalogCapability, ...]:
    """Adapt a CapabilityRegistry, CapabilitySpec iterable, or catalog entries."""

    raw = catalog.catalog() if hasattr(catalog, "catalog") else catalog
    entries = tuple(
        item if isinstance(item, CatalogCapability) else CatalogCapability.from_spec(item)
        for item in raw
    )
    ids = [item.capability_id for item in entries]
    if len(ids) != len(set(ids)):
        raise ValueError("catalog contains duplicate capability ids")
    return tuple(sorted(entries, key=lambda item: item.capability_id))


def resolve_profile(
    profile: ToolProfile, catalog: Any, *, require_every_selector: bool = True
) -> EffectiveToolAuthorization:
    entries = catalog_entries(catalog)
    resolved: dict[str, CatalogCapability] = {}
    for selector in profile.selectors:
        matches = [item for item in entries if selector.matches(item.capability_id, item.version)]
        if require_every_selector and not matches:
            raise LookupError(f"selector matched no catalog capability: {selector.selector}")
        if len(matches) > selector.max_matches:
            raise PermissionError(
                f"selector {selector.selector} expanded to {len(matches)} capabilities; "
                f"limit is {selector.max_matches}"
            )
        resolved.update((item.capability_id, item) for item in matches)
    if not resolved:
        raise LookupError(f"profile {profile.profile_id} resolved to an empty capability set")
    if not profile.allow_workspace_drafts and any(
        item.category == "workspace" for item in resolved.values()
    ):
        raise PermissionError("profile does not authorize Workspace draft capabilities")
    if profile.preview_only and any(
        not (item.read_only or item.category == "view") for item in resolved.values()
    ):
        raise PermissionError("preview-only profile resolved a mutating non-view capability")
    return _authorization((profile,), tuple(item.ref for item in resolved.values()))


def intersect_profiles(profiles: Sequence[ToolProfile], catalog: Any) -> EffectiveToolAuthorization:
    """Compose conflicting Skill grants by intersection, never union."""

    if not profiles:
        raise ValueError("at least one ToolProfile is required")
    resolved = [resolve_profile(profile, catalog) for profile in profiles]
    common = set(resolved[0].capability_refs)
    for authorization in resolved[1:]:
        common.intersection_update(authorization.capability_refs)
    if not common:
        raise PermissionError("ToolProfile intersection grants no common capability")
    return _authorization(tuple(profiles), tuple(sorted(common)))


def _authorization(
    profiles: Sequence[ToolProfile], capability_refs: tuple[str, ...]
) -> EffectiveToolAuthorization:
    scopes = set(profiles[0].scopes)
    access = set(profiles[0].access_classes)
    for profile in profiles[1:]:
        scopes.intersection_update(profile.scopes)
        access.intersection_update(profile.access_classes)
    header = {
        "profile_refs": sorted(profile.ref for profile in profiles),
        "capability_refs": sorted(capability_refs),
        "required_evidence": sorted({item for profile in profiles for item in profile.required_evidence}),
        "scopes": sorted(scopes),
        "access_classes": sorted(access),
        "max_result_items": min(profile.max_result_items for profile in profiles),
        "max_result_bytes": min(profile.max_result_bytes for profile in profiles),
        "required_validators": sorted({item for profile in profiles for item in profile.required_validators}),
        "allow_workspace_drafts": all(profile.allow_workspace_drafts for profile in profiles),
        "preview_only": any(profile.preview_only for profile in profiles),
    }
    return EffectiveToolAuthorization(
        **{key: tuple(value) if isinstance(value, list) else value for key, value in header.items()},
        permission_header_hash=canonical_hash(header),
    )


def project_tool_definitions(
    authorization: EffectiveToolAuthorization, catalog: Any
) -> tuple[dict[str, Any], ...]:
    """Project only the already-resolved explicit closure into model tools."""

    entries = {item.ref: item for item in catalog_entries(catalog)}
    missing = set(authorization.capability_refs) - set(entries)
    if missing:
        raise LookupError(f"permission header references absent catalog entries: {sorted(missing)}")
    return tuple(
        {
            "type": "function",
            "name": entries[ref].capability_id,
            "description": entries[ref].purpose,
            "parameters": dict(entries[ref].input_schema),
            "x-capability-version": entries[ref].version,
            "x-permission-header-hash": authorization.permission_header_hash,
        }
        for ref in authorization.capability_refs
    )


def assert_no_authorization_expansion(
    candidate: ToolProfile, baseline: ToolProfile, catalog: Any
) -> None:
    """Release gate: a changed profile may narrow, but never silently expand."""

    candidate_refs = set(resolve_profile(candidate, catalog).capability_refs)
    baseline_refs = set(resolve_profile(baseline, catalog).capability_refs)
    expanded = candidate_refs - baseline_refs
    if expanded:
        raise PermissionError(f"ToolProfile authorization expanded: {sorted(expanded)}")


def audit_catalog_coverage(
    catalog: Any,
    profiles: Iterable[ToolProfile],
    *,
    dispositions: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Require every catalog item to be LLM-profiled or explicitly non-LLM."""

    entries = catalog_entries(catalog)
    disposition_map = dict(dispositions or {})
    unknown_dispositions = set(disposition_map.values()) - CATALOG_DISPOSITIONS
    if unknown_dispositions:
        raise ValueError(f"unknown catalog dispositions: {sorted(unknown_dispositions)}")
    unknown_ids = set(disposition_map) - {item.capability_id for item in entries}
    if unknown_ids:
        raise ValueError(f"dispositions reference absent capabilities: {sorted(unknown_ids)}")
    covered: set[str] = set()
    for profile in profiles:
        covered.update(ref.rsplit("@", 1)[0] for ref in resolve_profile(profile, entries).capability_refs)
    missing = {
        item.capability_id for item in entries
        if item.capability_id not in covered and item.capability_id not in disposition_map
    }
    if missing:
        raise ValueError(f"catalog capabilities lack profile or disposition: {sorted(missing)}")
    return {
        item.capability_id: (
            "profiled" if item.capability_id in covered else disposition_map[item.capability_id]
        )
        for item in entries
    }


class ToolProfileRegistry:
    def __init__(self, trusted_root: str | Path) -> None:
        self.trusted_root = Path(trusted_root).resolve()
        self._profiles: dict[str, ToolProfile] = {}

    @classmethod
    def builtin(cls) -> "ToolProfileRegistry":
        root = Path(str(files("cdm_ir.skills").joinpath("specs_vnext_tools")))
        registry = cls(root)
        registry.load()
        return registry

    def load(self) -> None:
        if not self.trusted_root.is_dir():
            raise FileNotFoundError(self.trusted_root)
        loaded: dict[str, ToolProfile] = {}
        for path in sorted(self.trusted_root.glob("*.json")):
            if path.resolve().parent != self.trusted_root:
                raise ValueError("ToolProfileRegistry refuses paths outside its trusted root")
            payload = json.loads(path.read_text(encoding="utf-8"))
            values = payload if isinstance(payload, list) else [payload]
            for value in values:
                profile = ToolProfile.from_dict(value)
                if profile.profile_id in loaded:
                    raise ValueError(f"duplicate ToolProfile id: {profile.profile_id}")
                loaded[profile.profile_id] = profile
        self._profiles = loaded

    def get(self, profile_id: str) -> ToolProfile:
        try:
            return self._profiles[profile_id]
        except KeyError as error:
            raise KeyError(f"unknown ToolProfile: {profile_id}") from error

    def list(self) -> tuple[ToolProfile, ...]:
        return tuple(self._profiles[key] for key in sorted(self._profiles))

    def authorize(self, profile_ids: Sequence[str], catalog: Any) -> EffectiveToolAuthorization:
        profiles = tuple(self.get(profile_id) for profile_id in profile_ids)
        return resolve_profile(profiles[0], catalog) if len(profiles) == 1 else intersect_profiles(profiles, catalog)


def load_builtin_tool_profiles() -> ToolProfileRegistry:
    """Stable integration factory; does not modify existing SkillRegistry."""

    return ToolProfileRegistry.builtin()


def with_added_selector(profile: ToolProfile, selector: CapabilitySelector) -> ToolProfile:
    """Test/review helper for proving expansion gates fail closed."""

    return replace(profile, selectors=profile.selectors + (selector,))

