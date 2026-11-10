"""Canonical SceneScope tokens for 3D_Shower.

One scene has one token.  This module is the only parser: CLI, SceneRequest,
and the web index call it.  Drawing titles, filesystem paths, and unknown
disciplines are rejected.  Layer names and nearest-text matching are not
part of the grammar.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from cdm_ir.disciplines.registry import ALL_DISCIPLINES

DISCIPLINE_IDS = tuple(ALL_DISCIPLINES)
SCOPE_KINDS = (
    "project",
    "discipline",
    "storey",
    "discipline_storey",
    "object",
)
OBJECT_NAMESPACES = (
    "solid_id",
    "candidate_group_id",
    "building_object_id",
)
STOREY_ID_PATTERN = r"(?!\.+$)[A-Za-z0-9._-]+"
STOREY_REF_PATTERN = rf"^storey:{STOREY_ID_PATTERN}$"
_DISCIPLINE_ALT = "|".join(DISCIPLINE_IDS)
SCENE_SCOPE_PATTERN = (
    rf"^(project|building|discipline:(?:{_DISCIPLINE_ALT})|"
    rf"storey:{STOREY_ID_PATTERN}|"
    rf"discipline:(?:{_DISCIPLINE_ALT})\+storey:{STOREY_ID_PATTERN})$"
)
OBJECT_SCOPE_PATTERN = (
    r"^object:(solid_id|candidate_group_id|building_object_id):"
    r"((?![.]{2})(?!.*[\\/]).+)$"
)
# ui.show_scene accepts scene scopes plus single-object scopes: view.render
# .request produces the object bundle and ui.show_scene displays it.
UI_SCENE_SCOPE_PATTERN = rf"{SCENE_SCOPE_PATTERN}|{OBJECT_SCOPE_PATTERN}"

STOREY_REF_RE = re.compile(STOREY_REF_PATTERN)
SCENE_SCOPE_RE = re.compile(SCENE_SCOPE_PATTERN)
OBJECT_SCOPE_RE = re.compile(OBJECT_SCOPE_PATTERN)

_READ_ALIASES = frozenset({"global", "objects"})
_PROJECT_ALIASES = frozenset({"building", "global"})


def canonical_scene_scope(token: str) -> str:
    raw = str(token or "").strip()
    if raw in _PROJECT_ALIASES:
        return "project"
    return raw


@dataclass(frozen=True, slots=True)
class SceneScope:
    token: str
    kind: str
    disciplines: tuple[str, ...] = ()
    storey_ref: str | None = None
    object_namespace: str | None = None
    object_id: str | None = None


def is_storey_ref(value: str | None) -> bool:
    return bool(value) and STOREY_REF_RE.fullmatch(str(value).strip()) is not None


def parse_scene_scope(token: str) -> SceneScope:
    raw = str(token or "").strip()
    if not raw:
        raise ValueError("scene scope token is empty")
    if raw in {"project", "building"}:
        return SceneScope(token="project", kind="project")
    if raw.startswith("object:"):
        match = OBJECT_SCOPE_RE.fullmatch(raw)
        if match is None:
            raise ValueError(_object_scope_error(raw))
        namespace, object_id = match.group(1), match.group(2)
        if ".." in object_id or "/" in object_id or "\\" in object_id:
            raise ValueError(f"path-like token is not a scene scope: {raw!r}")
        if not object_id.strip():
            raise ValueError(f"invalid object scope token: {raw!r}")
        return SceneScope(
            token=raw,
            kind="object",
            object_namespace=namespace,
            object_id=object_id,
        )
    if SCENE_SCOPE_RE.fullmatch(raw):
        if "+storey:" in raw and raw.startswith("discipline:"):
            discipline_part, storey_part = raw.split("+", 1)
            discipline = discipline_part.split(":", 1)[1]
            return SceneScope(
                token=raw,
                kind="discipline_storey",
                disciplines=(discipline,),
                storey_ref=storey_part,
            )
        if raw.startswith("discipline:"):
            return SceneScope(
                token=raw,
                kind="discipline",
                disciplines=(raw.split(":", 1)[1],),
            )
        return SceneScope(token=raw, kind="storey", storey_ref=raw)
    raise ValueError(_invalid_scope_error(raw))


def compose_scene_scope(
    kind: str,
    *,
    discipline: str | None = None,
    storey_ref: str | None = None,
    object_namespace: str | None = None,
    object_id: str | None = None,
) -> str:
    kind_token = str(kind or "").strip()
    if kind_token not in SCOPE_KINDS:
        raise ValueError(f"unsupported scene scope kind: {kind_token!r}")
    if kind_token == "project":
        if discipline or storey_ref or object_namespace or object_id:
            raise ValueError("project scope does not take discipline, storey, or object fields")
        return "project"
    if kind_token == "discipline":
        return parse_scene_scope(f"discipline:{_require_discipline(discipline)}").token
    if kind_token == "storey":
        return parse_scene_scope(_require_storey_ref(storey_ref)).token
    if kind_token == "discipline_storey":
        token = (
            f"discipline:{_require_discipline(discipline)}+"
            f"{_require_storey_ref(storey_ref)}"
        )
        return parse_scene_scope(token).token
    namespace = str(object_namespace or "").strip()
    value = str(object_id or "").strip()
    if namespace not in OBJECT_NAMESPACES or not value:
        raise ValueError("object scope requires object_namespace and object_id")
    return parse_scene_scope(f"object:{namespace}:{value}").token


def compose_object_scope(namespace: str, object_id: str) -> str:
    return compose_scene_scope(
        "object",
        object_namespace=namespace,
        object_id=object_id,
    )


def _require_discipline(discipline: str | None) -> str:
    token = str(discipline or "").strip()
    if token not in DISCIPLINE_IDS:
        raise ValueError(f"unknown discipline: {discipline!r}")
    return token


def _require_storey_ref(storey_ref: str | None) -> str:
    token = str(storey_ref or "").strip()
    if not is_storey_ref(token):
        raise ValueError(
            f"storey ref must match {STOREY_REF_PATTERN}, not {storey_ref!r}"
        )
    return token


def _object_scope_error(raw: str) -> str:
    if ".." in raw or "/" in raw or "\\" in raw:
        return f"path-like token is not a scene scope: {raw!r}"
    return f"invalid object scope token: {raw!r}"


def _invalid_scope_error(raw: str) -> str:
    if raw in _READ_ALIASES:
        return f"alias {raw!r} is read-only; write a canonical scene scope token"
    if raw.startswith("discipline:"):
        return f"unknown or invalid discipline scope: {raw!r}"
    if ".." in raw or "/" in raw or "\\" in raw:
        return f"path-like token is not a scene scope: {raw!r}"
    return f"invalid scene scope token: {raw!r}"


__all__ = [
    "DISCIPLINE_IDS",
    "OBJECT_NAMESPACES",
    "OBJECT_SCOPE_PATTERN",
    "SCENE_SCOPE_PATTERN",
    "SCENE_SCOPE_RE",
    "SCOPE_KINDS",
    "UI_SCENE_SCOPE_PATTERN",
    "STOREY_REF_PATTERN",
    "STOREY_REF_RE",
    "SceneScope",
    "canonical_scene_scope",
    "compose_object_scope",
    "compose_scene_scope",
    "is_storey_ref",
    "parse_scene_scope",
]
