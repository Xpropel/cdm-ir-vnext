"""Resolve 3D_Shower packages for desktop media and ui.show_scene."""

from __future__ import annotations

import json
import re
from collections import OrderedDict
from pathlib import Path
from typing import Any, Mapping

from cdm_ir.preview.shower3d_scope import (
    SCENE_SCOPE_RE,
    canonical_scene_scope,
    parse_scene_scope,
)

from .catalog import check_token, resolve_under
from .errors import BridgeError

RENDER3D_PREFIX = "artifact:render3d:shower-3d@1.0.0:"
PUBLISHED_STEM = "published"
SAFE_SCENE_PART = re.compile(r"^[A-Za-z0-9._@#-]+$")
SCENE_SUFFIX_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
}
_DISCIPLINE_ZH = {
    "architecture": "建筑",
    "structure": "结构",
    "electrical": "电气",
    "hvac": "暖通",
    "plumbing": "给排水",
}


def parse_render3d_ref(artifact_ref: str) -> str | None:
    text = str(artifact_ref or "").strip()
    if not text.startswith(RENDER3D_PREFIX):
        return None
    stem = text[len(RENDER3D_PREFIX):]
    if not stem or not SAFE_SCENE_PART.match(stem) or ".." in stem:
        return None
    return stem


def render3d_ref(stem: str) -> str:
    return f"{RENDER3D_PREFIX}{stem}"


def scene_scope_ok(token: str) -> bool:
    text = str(token or "")
    if SCENE_SCOPE_RE.fullmatch(text):
        return True
    if not text.startswith("object:"):
        return False
    # Object scopes carry ledger ids; parse_scene_scope enforces the closed
    # namespace and rejects path-like ids ("..", slashes, absolute anchors).
    try:
        parse_scene_scope(text)
    except ValueError:
        return False
    return True


def scene_label(scene_scope: str) -> str:
    token = canonical_scene_scope(scene_scope)
    if token == "project":
        return "整栋"
    if token.startswith("discipline:") and "+storey:" in token:
        disc, storey = token.split("+storey:", 1)
        name = _DISCIPLINE_ZH.get(disc.split(":", 1)[-1], disc.split(":", 1)[-1])
        return f"{name} {storey} 层"
    if token.startswith("discipline:"):
        key = token.split(":", 1)[-1]
        return f"{_DISCIPLINE_ZH.get(key, key)}专业"
    if token.startswith("storey:"):
        return f"{token.split(':', 1)[-1]} 层"
    if token.startswith("object:"):
        parts = token.split(":", 2)
        if len(parts) == 3 and parts[2]:
            return f"构件 {parts[2]}"
    return token or "当前"


def _package_root_for_index(index: Path) -> Path:
    return index.parent


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


# Scope lists are cached per package signature so ui.show_scene does not
# re-read every scene.json on each request. build_shower3d_web rewrites the
# root manifest.json atomically on every rebuild, which rolls the signature.
_SCOPE_CACHE: OrderedDict[tuple[Any, ...], tuple[str, ...]] = OrderedDict()
_SCOPE_CACHE_LIMIT = 64


def _stat_signature(path: Path) -> tuple[int, int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return (stat.st_mtime_ns, stat.st_size)


def _package_signature(index: Path) -> tuple[Any, ...]:
    root = _package_root_for_index(index)
    return (
        str(index),
        _stat_signature(root / "manifest.json"),
        _stat_signature(index),
        _stat_signature(root / "scenes"),
    )


def _scopes_in_package(index: Path) -> list[str]:
    signature = _package_signature(index)
    cached = _SCOPE_CACHE.get(signature)
    if cached is not None:
        _SCOPE_CACHE.move_to_end(signature)
        return list(cached)
    scopes = _collect_package_scopes(index)
    _SCOPE_CACHE[signature] = tuple(scopes)
    while len(_SCOPE_CACHE) > _SCOPE_CACHE_LIMIT:
        _SCOPE_CACHE.popitem(last=False)
    return scopes


def _collect_package_scopes(index: Path) -> list[str]:
    root = _package_root_for_index(index)
    scopes: list[str] = []
    manifest = _read_json(root / "manifest.json")
    if isinstance(manifest, Mapping):
        for entry in manifest.get("scenes") or ():
            if isinstance(entry, Mapping):
                scope = str(entry.get("scope") or "").strip()
                if scope:
                    scopes.append(scope)
                request = entry.get("request")
                if isinstance(request, Mapping):
                    req_scope = str(request.get("scope") or "").strip()
                    if req_scope:
                        scopes.append(req_scope)
    if scopes:
        # The published root manifest is the loading contract; a shard it
        # does not list is unpublished and must not be served from a scan.
        return list(dict.fromkeys(scopes))
    for scene_path in root.rglob("scene.json"):
        payload = _read_json(scene_path)
        if not isinstance(payload, Mapping):
            continue
        scope = str(payload.get("scope") or "").strip()
        if scope:
            scopes.append(scope)
        request = payload.get("request")
        if isinstance(request, Mapping):
            req_scope = str(request.get("scope") or "").strip()
            if req_scope:
                scopes.append(req_scope)
    return list(dict.fromkeys(scopes))


def published_shower_index(outputs_dir: Path) -> Path | None:
    """Compiler-profile package at ``outputs/3D_Shower``, sibling of project folders.

    Path stays under ``outputs_dir``. Windows and POSIX both reject ``..`` via resolve.
    """

    try:
        root = Path(outputs_dir).expanduser().resolve()
    except (OSError, RuntimeError):
        return None
    if not root.is_dir():
        return None
    index = root / "3D_Shower" / "index.html"
    try:
        resolved = index.resolve()
    except OSError:
        return None
    if not resolved.is_file() or not resolved.is_relative_to(root):
        return None
    return resolved


def apply_shared_shower_readiness(
    result: Mapping[str, Any],
    outputs_dir: Path,
) -> dict[str, Any]:
    """Promote readiness when the sibling published package exists."""

    payload = dict(result)
    if payload.get("interactive"):
        return payload
    if published_shower_index(outputs_dir) is None:
        return payload
    codes = [
        str(item)
        for item in (payload.get("reason_codes") or ())
        if str(item) != "missing_shower3d_package"
    ]
    payload["ready"] = True
    payload["interactive"] = True
    payload["reason_codes"] = codes
    payload["note"] = (
        "已有 outputs/3D_Shower 发布包，可在展示区打开。"
        "building-model 与结构实体几何只是次级提示，不是 matplotlib PNG。"
    )
    return payload


def _iter_package_indexes(outputs_dir: Path, project_id: str, artifacts_root: Path | None) -> list[tuple[str, Path]]:
    token = check_token(project_id, kind="project_id")
    pairs: list[tuple[str, Path]] = []
    search_roots: list[Path] = []
    if artifacts_root is not None:
        search_roots.append(Path(artifacts_root))
    search_roots.append(resolve_under(outputs_dir, token))
    seen: set[Path] = set()
    shared = published_shower_index(outputs_dir)
    if shared is not None:
        seen.add(shared)
        pairs.append((PUBLISHED_STEM, shared))
    for base in search_roots:
        try:
            root = base.expanduser().resolve()
        except OSError:
            continue
        if not root.is_dir():
            continue
        published = [
            root / "3D_Shower" / "index.html",
            root / "outputs" / "3D_Shower" / "index.html",
        ]
        for index in published:
            if index.is_file():
                resolved = index.resolve()
                if resolved not in seen:
                    seen.add(resolved)
                    pairs.append((PUBLISHED_STEM, resolved))
        artifacts = root / "artifacts" / "render3d"
        if not artifacts.is_dir():
            continue
        try:
            children = sorted(artifacts.iterdir(), key=lambda item: item.name)
        except OSError:
            continue
        for child in children:
            if not child.is_dir() or not SAFE_SCENE_PART.match(child.name):
                continue
            index = child / "3D_Shower" / "index.html"
            if not index.is_file():
                continue
            resolved = index.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            pairs.append((child.name, resolved))
    return pairs


def resolve_scene_package(
    *,
    outputs_dir: Path,
    project_id: str,
    artifacts_root: Path | None,
    scene_scope: str,
    artifact_ref: str | None,
) -> dict[str, Any]:
    if not scene_scope_ok(scene_scope):
        return {"status": "blocked", "reason_code": "invalid_input", "artifact_ref": None}
    wanted = canonical_scene_scope(scene_scope)
    if artifact_ref:
        stem = parse_render3d_ref(artifact_ref)
        if stem is None:
            return {"status": "blocked", "reason_code": "invalid_input", "artifact_ref": None}
        index = resolve_scene_index(
            outputs_dir=outputs_dir,
            project_id=project_id,
            artifacts_root=artifacts_root,
            stem=stem,
        )
        if index is None:
            return {"status": "unavailable", "reason_code": "scope_shard_missing", "artifact_ref": None}
        return {
            "status": "ok",
            "reason_code": None,
            "artifact_ref": render3d_ref(stem),
            "stem": stem,
        }
    for stem, index in _iter_package_indexes(outputs_dir, project_id, artifacts_root):
        scopes = _scopes_in_package(index)
        if wanted in scopes or scene_scope in scopes or (
            wanted == "project" and stem == PUBLISHED_STEM
        ):
            return {
                "status": "ok",
                "reason_code": None,
                "artifact_ref": render3d_ref(stem),
                "stem": stem,
            }
    return {"status": "unavailable", "reason_code": "scope_shard_missing", "artifact_ref": None}


def resolve_scene_index(
    *,
    outputs_dir: Path,
    project_id: str,
    artifacts_root: Path | None,
    stem: str,
) -> Path | None:
    if not SAFE_SCENE_PART.match(stem) or ".." in stem:
        return None
    token = check_token(project_id, kind="project_id")
    candidates: list[Path] = []
    roots: list[Path] = []
    if artifacts_root is not None:
        roots.append(Path(artifacts_root))
    roots.append(resolve_under(outputs_dir, token))
    for root in roots:
        try:
            base = root.expanduser().resolve()
        except OSError:
            continue
        if stem == PUBLISHED_STEM:
            candidates.extend((
                base / "3D_Shower" / "index.html",
                base / "outputs" / "3D_Shower" / "index.html",
            ))
        else:
            candidates.append(base / "artifacts" / "render3d" / stem / "3D_Shower" / "index.html")
    if stem == PUBLISHED_STEM:
        shared = published_shower_index(outputs_dir)
        if shared is not None:
            candidates.append(shared)
    for path in candidates:
        if path.is_file():
            return path.resolve()
    return None


def resolve_scene_media(
    *,
    outputs_dir: Path,
    project_id: str,
    artifacts_root: Path | None,
    stem: str,
    relpath: str,
) -> tuple[Path, str]:
    index = resolve_scene_index(
        outputs_dir=outputs_dir,
        project_id=project_id,
        artifacts_root=artifacts_root,
        stem=stem,
    )
    if index is None:
        raise BridgeError("not_found", f"scene package not found: {stem}")
    package = index.parent
    parts = [part for part in str(relpath or "").split("/") if part]
    if not parts:
        parts = ["index.html"]
    for part in parts:
        if not SAFE_SCENE_PART.match(part) or part in {".", ".."}:
            raise BridgeError("path_escape", f"illegal scene path: {relpath!r}")
    suffix = Path(parts[-1]).suffix.casefold()
    if suffix not in SCENE_SUFFIX_TYPES:
        raise BridgeError("path_escape", f"illegal scene media: {parts[-1]!r}")
    path = resolve_under(package, *parts)
    if not path.is_file():
        raise BridgeError("not_found", f"scene media not found: {relpath}")
    return path, SCENE_SUFFIX_TYPES[suffix]


__all__ = [
    "PUBLISHED_STEM",
    "RENDER3D_PREFIX",
    "apply_shared_shower_readiness",
    "parse_render3d_ref",
    "published_shower_index",
    "render3d_ref",
    "resolve_scene_index",
    "resolve_scene_media",
    "resolve_scene_package",
    "scene_label",
    "scene_scope_ok",
]
