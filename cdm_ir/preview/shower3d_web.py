"""Build the versioned, offline Web shell for ``3D_Shower`` scene packages.

The scene compiler owns ``scenes/*/scene.data.js``.  This module only indexes
those immutable packages and copies the checked-in viewer assets.  It can run
against a newly-created/empty shower directory and never reads legacy
``outputs`` content.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Mapping, Sequence


WEB_MANIFEST_SCHEMA_ID = "cdm.shower3d_web_manifest/1.1.0"
WEB_MANIFEST_SCHEMA_VERSION = "1.1.0"
WEB_VIEWER_VERSION = "2.2.0"
SCOPE_KIND_ORDER = (
    "project",
    "discipline",
    "storey",
    "discipline_storey",
    "object",
)
ASSET_SOURCE_DIR = Path(__file__).with_name("assets") / "shower3d"
ASSET_FILENAMES = (
    "index.html",
    "shower3d-core.js",
    "shower3d-engine.js",
    "shower3d-card.js",
    "shower3d-stage.js",
    "shower3d-gl.js",
    "shower3d.js",
    "shower3d.css",
)


@dataclass(frozen=True, slots=True)
class Shower3DWebPackage:
    root: Path
    index_path: Path
    manifest_path: Path
    manifest_data_path: Path
    manifest: Mapping[str, Any]


def build_shower3d_web(
    shower_root: str | Path,
    *,
    default_scene_id: str | None = None,
    generated_at: str | None = None,
    facet_storeys: Sequence[str] | None = None,
    facet_disciplines: Sequence[str] | None = None,
) -> Shower3DWebPackage:
    """Install the static viewer and index every valid scene package below it.

    An empty ``shower_root`` is valid: the generated viewer opens with a clear
    no-scene state and can be rebuilt after scene packages are added.
    """

    root = Path(shower_root)
    root.mkdir(parents=True, exist_ok=True)
    _validate_asset_sources()

    assets_dir = root / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    for filename in ASSET_FILENAMES:
        source = ASSET_SOURCE_DIR / filename
        target = root / filename if filename == "index.html" else assets_dir / filename
        _copy_atomic(source, target)

    scenes = _discover_scenes(root)
    available_ids = {str(item["scene_id"]) for item in scenes}
    if default_scene_id is not None and default_scene_id not in available_ids:
        raise ValueError(f"default scene is not indexed: {default_scene_id}")
    default_id = default_scene_id or _choose_default_scene(scenes)
    facets = _index_facets(
        scenes,
        storeys=facet_storeys,
        disciplines=facet_disciplines,
    )
    shard_index = _shard_index(scenes, facets)

    assets = {
        filename: {
            "path": filename if filename == "index.html" else f"assets/{filename}",
            "sha256": _sha256(
                root / filename if filename == "index.html" else assets_dir / filename
            ),
        }
        for filename in ASSET_FILENAMES
    }
    stable_payload = {
        "schema_id": WEB_MANIFEST_SCHEMA_ID,
        "schema_version": WEB_MANIFEST_SCHEMA_VERSION,
        "viewer_version": WEB_VIEWER_VERSION,
        "default_scene_id": default_id,
        "facets": facets,
        "shard_index": shard_index,
        "scenes": scenes,
        "assets": assets,
        "entrypoint": "index.html",
    }
    content_hash = hashlib.sha256(
        json.dumps(
            stable_payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    manifest = {
        **stable_payload,
        "content_hash": content_hash,
        "generated_at": generated_at or datetime.now(timezone.utc).isoformat(),
        "integration": {
            "artifact_role": "viewer",
            "viewer_kind": "3d",
            "entrypoint": "index.html",
            "manifest": "manifest.json",
        },
    }
    manifest_path = root / "manifest.json"
    manifest_data_path = root / "manifest.data.js"
    _write_text_atomic(
        manifest_path,
        json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
    )
    _write_text_atomic(
        manifest_data_path,
        "window.CDM_IR_3D_MANIFEST = "
        + json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        + ";\n",
    )
    return Shower3DWebPackage(
        root=root,
        index_path=root / "index.html",
        manifest_path=manifest_path,
        manifest_data_path=manifest_data_path,
        manifest=manifest,
    )


def viewer_manifest_entry(
    package: Shower3DWebPackage,
    *,
    relative_prefix: str = "3D_Shower",
) -> dict[str, Any]:
    """Return a non-mutating hook suitable for a project artifact manifest."""

    prefix = str(relative_prefix).strip().strip("/")
    base = f"{prefix}/" if prefix else ""
    return {
        "artifact_role": "viewer",
        "viewer_kind": "3d",
        "schema_id": WEB_MANIFEST_SCHEMA_ID,
        "schema_version": WEB_MANIFEST_SCHEMA_VERSION,
        "viewer_version": WEB_VIEWER_VERSION,
        "content_hash": package.manifest["content_hash"],
        "entrypoint": base + "index.html",
        "manifest": base + "manifest.json",
        "scene_count": len(package.manifest["scenes"]),
        "default_scene_id": package.manifest["default_scene_id"],
    }


def _discover_scenes(root: Path) -> list[dict[str, Any]]:
    scenes: list[dict[str, Any]] = []
    scenes_root = root / "scenes"
    if not scenes_root.is_dir():
        return scenes
    resolved_scenes_root = scenes_root.resolve(strict=True)
    for path in sorted(scenes_root.glob("*/manifest.json")):
        scene_dir = path.parent
        resolved_scene_dir = scene_dir.resolve(strict=True)
        _require_within(
            resolved_scene_dir,
            resolved_scenes_root,
            label=f"scene directory escapes scenes root: {scene_dir}",
        )
        _require_within(
            path.resolve(strict=True),
            resolved_scene_dir,
            label=f"scene manifest symlink escapes scene directory: {path}",
        )
        payload = json.loads(path.read_text(encoding="utf-8"))
        scene_id = str(payload.get("scene_id") or "").strip()
        content_hash = str(payload.get("content_hash") or "").strip()
        request = payload.get("request")
        files = payload.get("files")
        if not scene_id or not content_hash or not isinstance(request, Mapping):
            raise ValueError(f"invalid scene manifest: {path}")
        if not isinstance(files, Mapping):
            raise ValueError(f"scene manifest has no files map: {path}")
        data_path = _safe_scene_file(
            scene_dir,
            files.get("data_js") or "scene.data.js",
            field_name="files.data_js",
        )
        scene_path = _safe_scene_file(
            scene_dir,
            files.get("scene") or "scene.json",
            field_name="files.scene",
        )
        listed_manifest = _safe_scene_file(
            scene_dir,
            files.get("manifest") or path.name,
            field_name="files.manifest",
        )
        if listed_manifest.resolve(strict=True) != path.resolve(strict=True):
            raise ValueError(f"files.manifest does not identify the loaded manifest: {path}")
        data_relative = data_path.relative_to(root).as_posix()
        scene_relative = scene_path.relative_to(root).as_posix()
        manifest_relative = listed_manifest.relative_to(root).as_posix()
        scope = str(payload.get("scope") or request.get("scope") or "")
        scope_kind = str(
            payload.get("scope_kind") or request.get("scope_kind") or _scope_kind_of(scope)
        )
        disciplines = [
            str(item)
            for item in (
                payload.get("disciplines")
                if isinstance(payload.get("disciplines"), list)
                else request.get("disciplines") or ()
            )
            if str(item)
        ]
        storey_refs = [
            str(item)
            for item in (
                payload.get("storey_refs")
                if isinstance(payload.get("storey_refs"), list)
                else request.get("storey_refs") or ()
            )
            if str(item)
        ]
        counts = dict(payload.get("counts") or {})
        empty = bool(payload.get("empty")) if "empty" in payload else int(counts.get("objects") or 0) == 0
        scenes.append(
            {
                "scene_id": scene_id,
                "content_hash": content_hash,
                "complete": bool(payload.get("complete")),
                "empty": empty,
                "scope": scope,
                "scope_kind": scope_kind,
                "disciplines": disciplines,
                "storey_refs": storey_refs,
                "request": dict(request),
                "counts": counts,
                "data_path": data_relative,
                "scene_path": scene_relative,
                "manifest_path": manifest_relative,
                "label": _scene_label(payload),
            }
        )
    scenes.sort(
        key=lambda item: (
            _kind_rank(str(item.get("scope_kind") or "")),
            item["scene_id"],
        )
    )
    return scenes


def _safe_scene_file(
    scene_dir: Path,
    raw_path: Any,
    *,
    field_name: str,
) -> Path:
    if not isinstance(raw_path, str) or not raw_path or "\\" in raw_path or "\0" in raw_path:
        raise ValueError(f"unsafe {field_name}: {raw_path!r}")
    relative = PurePosixPath(raw_path)
    if (
        relative.is_absolute()
        or relative.as_posix() != raw_path
        or any(part in {"", ".", ".."} for part in relative.parts)
    ):
        raise ValueError(f"unsafe {field_name}: {raw_path!r}")
    candidate = scene_dir.joinpath(*relative.parts)
    try:
        resolved_candidate = candidate.resolve(strict=True)
    except FileNotFoundError as error:
        raise ValueError(f"scene package is incomplete: {candidate}") from error
    resolved_scene_dir = scene_dir.resolve(strict=True)
    _require_within(
        resolved_candidate,
        resolved_scene_dir,
        label=f"{field_name} escapes scene directory: {raw_path!r}",
    )
    if not candidate.is_file():
        raise ValueError(f"scene package file is not regular: {candidate}")
    return candidate


def _require_within(child: Path, parent: Path, *, label: str) -> None:
    try:
        child.relative_to(parent)
    except ValueError as error:
        raise ValueError(label) from error


def _scene_label(manifest: Mapping[str, Any]) -> str:
    request = manifest.get("request") if isinstance(manifest.get("request"), Mapping) else {}
    scope = str(manifest.get("scope") or request.get("scope") or "scene")
    kind = str(
        manifest.get("scope_kind") or request.get("scope_kind") or _scope_kind_of(scope)
    )
    projects = ", ".join(str(item) for item in request.get("project_refs") or ())
    disciplines = "/".join(
        str(item)
        for item in (manifest.get("disciplines") or request.get("disciplines") or ())
        if str(item)
    )
    storey_refs = [
        str(item)
        for item in (manifest.get("storey_refs") or request.get("storey_refs") or ())
        if str(item)
    ]
    counts = manifest.get("counts") if isinstance(manifest.get("counts"), Mapping) else {}
    count = int(counts.get("objects") or 0)
    kind_labels = {
        "project": "项目",
        "discipline": "专业",
        "storey": "楼层",
        "discipline_storey": "专业×楼层",
        "object": "构件",
    }
    scope_label = kind_labels.get(kind, "项目" if scope in {"project", "global"} else "局部")
    if kind == "storey":
        detail = storey_refs[0] if storey_refs else scope
    elif kind == "discipline":
        detail = disciplines
    elif kind == "discipline_storey":
        storey = storey_refs[0] if storey_refs else ""
        detail = f"{disciplines}+{storey}" if disciplines and storey else scope
    elif kind == "object":
        detail = scope
    else:
        detail = projects
    return f"{scope_label} · {detail or '未命名工程'} · {count} 个对象"


def _choose_default_scene(scenes: list[Mapping[str, Any]]) -> str | None:
    if not scenes:
        return None
    return str(scenes[0]["scene_id"])


def _scope_kind_of(scope: str) -> str:
    token = str(scope or "")
    if token in {"project", "global"}:
        return "project"
    if token == "objects" or token.startswith("object:"):
        return "object"
    if "+storey:" in token:
        return "discipline_storey"
    if token.startswith("discipline:"):
        return "discipline"
    if token.startswith("storey:"):
        return "storey"
    return "project"


def _kind_rank(kind: str) -> int:
    try:
        return SCOPE_KIND_ORDER.index(kind)
    except ValueError:
        return len(SCOPE_KIND_ORDER)


def _shard_index(
    scenes: Sequence[Mapping[str, Any]],
    facets: Mapping[str, Sequence[str]],
) -> dict[str, Any]:
    storeys = [str(item) for item in facets.get("storeys") or () if str(item)]
    disciplines = [str(item) for item in facets.get("disciplines") or () if str(item)]
    scopes = {str(item.get("scope") or "") for item in scenes}
    first = storeys[0] if storeys else None
    first_paint: dict[str, list[str]] = {}
    if first and first in scopes:
        first_paint["project"] = [first]
    elif "project" in scopes:
        first_paint["project"] = ["project"]
    for discipline in disciplines:
        wide = f"discipline:{discipline}"
        combo = f"{wide}+{first}" if first else ""
        if combo and combo in scopes:
            first_paint[wide] = [combo]
        elif wide in scopes:
            first_paint[wide] = [wide]
    by_storey: dict[str, list[dict[str, Any]]] = {}
    for scene in scenes:
        kind = str(scene.get("scope_kind") or "")
        if kind not in {"storey", "discipline_storey"}:
            continue
        entry = {
            "scope": scene.get("scope"),
            "scene_id": scene.get("scene_id"),
            "data_path": scene.get("data_path"),
            "counts": scene.get("counts") or {},
            "scope_kind": kind,
        }
        for ref in scene.get("storey_refs") or ():
            token = str(ref)
            if not token:
                continue
            by_storey.setdefault(token, []).append(entry)
    by_solid_type: dict[str, list[str]] = {}
    for scene in scenes:
        counts = scene.get("counts") if isinstance(scene.get("counts"), Mapping) else {}
        by_type = counts.get("by_solid_type") if isinstance(counts.get("by_solid_type"), Mapping) else {}
        scope = str(scene.get("scope") or "")
        for solid_type, count in by_type.items():
            if not count:
                continue
            by_solid_type.setdefault(str(solid_type), []).append(scope)
    return {
        "strategy": "storey",
        "first_paint": first_paint,
        "by_storey": by_storey,
        "by_solid_type": {key: sorted(set(values)) for key, values in by_solid_type.items()},
        "wide_scopes": [
            str(item.get("scope") or "")
            for item in scenes
            if str(item.get("scope_kind") or "") in {"project", "discipline"}
        ],
        "shards": [
            {
                "scope": item.get("scope"),
                "scene_id": item.get("scene_id"),
                "data_path": item.get("data_path"),
                "scope_kind": item.get("scope_kind"),
                "counts": item.get("counts") or {},
            }
            for item in scenes
        ],
    }


def _index_facets(
    scenes: Sequence[Mapping[str, Any]],
    *,
    storeys: Sequence[str] | None = None,
    disciplines: Sequence[str] | None = None,
) -> dict[str, list[str]]:
    kinds: list[str] = []
    for kind in SCOPE_KIND_ORDER:
        if any(str(item.get("scope_kind") or "") == kind for item in scenes):
            kinds.append(kind)
    found_disciplines: list[str] = []
    for item in disciplines or ():
        token = str(item)
        if token and token not in found_disciplines:
            found_disciplines.append(token)
    for scene in scenes:
        for token in scene.get("disciplines") or ():
            value = str(token)
            if value and value not in found_disciplines:
                found_disciplines.append(value)
    found_storeys: list[str] = []
    for item in storeys or ():
        token = str(item)
        if token and token not in found_storeys:
            found_storeys.append(token)
    for scene in scenes:
        for token in scene.get("storey_refs") or ():
            value = str(token)
            if value and value not in found_storeys:
                found_storeys.append(value)
    solid_types: list[str] = []
    for scene in scenes:
        counts = scene.get("counts") if isinstance(scene.get("counts"), Mapping) else {}
        by_type = counts.get("by_solid_type") if isinstance(counts.get("by_solid_type"), Mapping) else {}
        for token in by_type:
            value = str(token)
            if value and value not in solid_types:
                solid_types.append(value)
    return {
        "scope_kinds": kinds,
        "disciplines": found_disciplines,
        "storeys": found_storeys,
        "solid_types": sorted(solid_types),
    }


def _validate_asset_sources() -> None:
    missing = [name for name in ASSET_FILENAMES if not (ASSET_SOURCE_DIR / name).is_file()]
    if missing:
        raise FileNotFoundError(f"3D_Shower Web assets missing: {missing}")


def _copy_atomic(source: Path, target: Path) -> None:
    temporary = target.with_name(target.name + ".tmp")
    shutil.copyfile(source, temporary)
    temporary.replace(target)


def _write_text_atomic(path: Path, content: str) -> None:
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(content, encoding="utf-8")
    temporary.replace(path)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


__all__ = [
    "ASSET_FILENAMES",
    "ASSET_SOURCE_DIR",
    "Shower3DWebPackage",
    "WEB_MANIFEST_SCHEMA_ID",
    "WEB_MANIFEST_SCHEMA_VERSION",
    "WEB_VIEWER_VERSION",
    "build_shower3d_web",
    "viewer_manifest_entry",
]
