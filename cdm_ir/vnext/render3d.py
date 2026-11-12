"""Server-side 3D_Shower renderer for view.render.request and view.render.scene.

Object renders take schema refs (object_revision_ref / dimension / format).
Scene renders take a closed scene_scope token and write one matching shard.
The tool result carries artifact_ref only — never paths, bytes, or base64.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from pathlib import Path
from typing import Any, Mapping

from cdm_ir.kernel import canonical_hash
from cdm_ir.ledger.models import GeometryBinding
from cdm_ir.preview.shower3d_scope import canonical_scene_scope, parse_scene_scope


RENDERER_ID = "shower-3d"
RENDERER_VERSION = "1.0.0"
RENDER_DIR = "render3d"
RENDER_FORMAT = "html"
SOURCE_DIRS = ("solids", "3d_source")
SOURCE_MARKER = Path("components") / "solid_objects" / "observations.jsonl"
SCENE_INPUT_STAMP_PATHS = (
    SOURCE_MARKER,
    Path("spatial-observations") / "candidate_groups.jsonl",
    Path("building-model") / "building_objects.jsonl",
    Path("building-model") / "object_bindings.jsonl",
    Path("building-model") / "building_relations.jsonl",
    Path("components") / "vertical_system" / "observations.json",
    Path("components") / "opening_height" / "observations.jsonl",
    Path("components") / "door_window_styler" / "observations.jsonl",
)
OBJECT_ID_PROPERTIES = ("solid_id", "candidate_group_id", "building_object_id")
# building-model import commits the building_objects.jsonl object id under the
# property name compiler_object_id; it is the same identifier the 3D scene
# builder exposes as building_object_ids, so claim it for that namespace.
OBJECT_ID_PROPERTY_ALIASES = {"compiler_object_id": "building_object_id"}
_SCOPE_PREFIXES = (
    ("solid:", "solid_id"),
    ("candidate-group:", "candidate_group_id"),
    ("building-object:", "building_object_id"),
)
_SAFE_TOKEN = re.compile(r"[^A-Za-z0-9._-]+")


def _import_shower3d():
    """Lazy import so a missing 3D stack becomes a controlled status."""

    from cdm_ir.preview.object_view3d import ObjectView3D
    from cdm_ir.preview.shower3d_project import build_projects_scene
    from cdm_ir.preview.shower3d_scene import SceneRequest

    return {
        "ObjectView3D": ObjectView3D,
        "build_projects_scene": build_projects_scene,
        "SceneRequest": SceneRequest,
    }


def _controlled(
    *,
    status: str,
    warning: str,
    artifact_ref: str = "",
) -> dict[str, Any]:
    return {
        "artifact_ref": artifact_ref,
        "status": status,
        "warnings": [warning],
    }


def _unsupported(
    request_kind: str, descriptor: Mapping[str, Any], format: str, warning: str
) -> dict[str, Any]:
    return _controlled(
        status="unsupported",
        warning=warning,
        artifact_ref="artifact:unsupported:" + canonical_hash({
            "request_kind": request_kind,
            "descriptor": descriptor,
            "format": format,
        }),
    )


class Shower3DRenderer:
    """DeterministicArtifactRenderer backed by a single-object 3D_Shower bundle."""

    def __init__(
        self,
        layout: Any,
        *,
        view_service: Any | None = None,
        outputs_root: str | Path | None = None,
        runtime_scene: Any | None = None,
    ) -> None:
        self.layout = layout
        self.view_service = view_service
        # Read-only compiler outputs root (set_compiler_outputs_ref). Real
        # projects keep their only 3D solids source there; artifacts/ holds
        # sources only when a test (or a future pipeline) stages them.
        self.outputs_root = outputs_root
        # cdm_ir.scene3d.service.RuntimeSceneService: scenes assembled from the
        # runtime extractors' cards; None answers keep the compiled-solids path.
        self.runtime_scene = runtime_scene

    @property
    def root(self) -> Path:
        return Path(self.layout.root)

    def request(
        self, *, request_kind: str, descriptor: Mapping[str, Any], format: str
    ) -> Mapping[str, Any]:
        kind = str(request_kind or "")
        fmt = str(format or "").casefold()
        dimension = str(descriptor.get("dimension") or "").casefold()
        if kind != "render" or dimension != "3d" or fmt != RENDER_FORMAT:
            return _unsupported(
                kind, descriptor, fmt,
                "3D_Shower renders only request_kind=render dimension=3d format=html",
            )
        try:
            shower = _import_shower3d()
        except ImportError as error:
            return _controlled(
                status="renderer_unavailable",
                warning=f"renderer_unavailable: {error}",
            )
        mapping = self.resolve_object_ref(descriptor)
        if mapping is None:
            return _controlled(
                status="unavailable",
                warning="unknown object mapping to an exact 3D solid, candidate, or building-object id",
            )
        namespace, object_id = mapping
        source = self.resolve_3d_source(descriptor)
        if source is None:
            return _controlled(
                status="unavailable",
                warning="no 3d source under artifacts/ or compiler outputs for the requested object",
            )
        destination = self._bundle_root(descriptor, fmt)
        if destination is None:
            return _controlled(
                status="unavailable",
                warning="3D render destination escaped artifacts/",
            )
        if destination.exists():
            shutil.rmtree(destination)
        destination.mkdir(parents=True, exist_ok=True)
        request_kwargs: dict[str, Any] = {
            "project_refs": (source.name,),
            "scope": "objects",
        }
        if namespace == "solid_id":
            request_kwargs["solid_ids"] = (object_id,)
        elif namespace == "candidate_group_id":
            request_kwargs["candidate_group_ids"] = (object_id,)
        else:
            request_kwargs["building_object_ids"] = (object_id,)
        try:
            request = shower["SceneRequest"](**request_kwargs)
            result = shower["build_projects_scene"](
                project_roots=(source,),
                request=request,
                outputs_root=destination,
            )
        except Exception as error:  # noqa: BLE001 — harness must not raise to the LLM
            if destination.exists():
                shutil.rmtree(destination, ignore_errors=True)
            return _controlled(
                status="unavailable",
                warning=f"3D_Shower render failed: {type(error).__name__}: {error}",
            )
        objects = tuple(result.bundle.objects)
        # solid_id / candidate_group_id are 1:1 with scene objects.  One bound
        # building object may legitimately span several per-storey segments;
        # every returned segment must still carry the exact requested id.
        if namespace == "building_object_id":
            resolved_exactly = bool(objects) and all(
                object_id in item.building_object_ids for item in objects
            )
        else:
            resolved_exactly = len(objects) == 1
        if not resolved_exactly:
            if destination.exists():
                shutil.rmtree(destination, ignore_errors=True)
            return _controlled(
                status="unavailable",
                warning="3D_Shower did not resolve exactly the requested object",
            )
        index = result.web_package.index_path
        scene_path = result.scene_package.scene_path
        if not index.is_file() or not scene_path.is_file():
            if destination.exists():
                shutil.rmtree(destination, ignore_errors=True)
            return _controlled(
                status="unavailable",
                warning="3D_Shower did not write index.html and scene.json",
            )
        views = tuple(
            shower["ObjectView3D"](
                scene_object=item,
                namespace=namespace,
                value=object_id,
            )
            for item in objects
        )
        if len(views) == 1:
            view_payload: Any = views[0].to_dict()
        else:
            view_payload = {
                "query": {"namespace": namespace, "value": object_id},
                "segment_count": len(views),
                "segments": [item.to_dict() for item in views],
            }
        view_path = result.web_package.root / "object_view.json"
        try:
            view_path.write_text(
                json.dumps(view_payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        except OSError:
            pass
        stem = destination.name
        return {
            "artifact_ref": f"artifact:render3d:{RENDERER_ID}@{RENDERER_VERSION}:{stem}",
            "status": "completed",
            "warnings": (),
        }

    def request_scene(self, request: Mapping[str, Any]) -> Mapping[str, Any]:
        """Build one 3D_Shower shard for a closed scene_scope token."""

        scene_scope = str(request.get("scene_scope") or "")
        fmt = str(request.get("format") or "").casefold()
        if fmt != RENDER_FORMAT:
            return _controlled(
                status="unsupported",
                warning="3D_Shower scene renders only format=html",
            )
        if _path_like_scope_token(scene_scope):
            return _controlled(
                status="unavailable",
                warning=f"path-like token is not a scene scope: {scene_scope!r}",
            )
        try:
            parsed = parse_scene_scope(scene_scope)
        except ValueError as error:
            return _controlled(
                status="unavailable",
                warning=str(error),
            )
        if parsed.kind == "object":
            return _controlled(
                status="unavailable",
                warning="object scope stays on view.render.request",
            )
        if self.runtime_scene is not None:
            destination = self._scene_bundle_root(parsed.token, fmt)
            if destination is not None:
                try:
                    answer = self.runtime_scene.request(parsed.token, destination)
                except Exception as error:  # noqa: BLE001 — harness must not raise to the LLM
                    answer = _controlled(
                        status="unavailable",
                        warning=f"3D runtime assembly failed: {type(error).__name__}: {error}",
                    )
                if answer is not None:
                    return answer
        try:
            shower = _import_shower3d()
        except ImportError as error:
            return _controlled(
                status="renderer_unavailable",
                warning=f"renderer_unavailable: {error}",
            )
        sources = self.discover_scene_sources()
        if not sources:
            return _controlled(
                status="unavailable",
                warning="no 3d source under artifacts/ or compiler outputs for the requested scene",
            )
        destination = self._scene_bundle_root(parsed.token, fmt)
        if destination is None:
            return _controlled(
                status="unavailable",
                warning="3D scene destination escaped artifacts/",
            )
        stamp = _sources_stamp(sources)
        reused = _reusable_scene_package(destination, stamp, parsed.token)
        if reused is not None:
            return reused
        if destination.exists():
            shutil.rmtree(destination)
        destination.mkdir(parents=True, exist_ok=True)
        emit_shards = parsed.kind in {"project", "discipline"}
        try:
            scene_request = shower["SceneRequest"](
                project_refs=tuple(source.name for source in sources),
                scope=parsed.token,
            )
            result = shower["build_projects_scene"](
                project_roots=sources,
                request=scene_request,
                outputs_root=destination,
                allow_empty=True,
                emit_shards=emit_shards,
            )
        except Exception as error:  # noqa: BLE001 — harness must not raise to the LLM
            if destination.exists():
                shutil.rmtree(destination, ignore_errors=True)
            return _controlled(
                status="unavailable",
                warning=f"3D_Shower scene render failed: {type(error).__name__}: {error}",
            )
        index = result.web_package.index_path if result.web_package is not None else None
        scene_path = result.scene_package.scene_path
        if index is None or not index.is_file() or not scene_path.is_file():
            if destination.exists():
                shutil.rmtree(destination, ignore_errors=True)
            return _controlled(
                status="unavailable",
                warning="3D_Shower did not write index.html and scene.json",
            )
        _write_input_stamp(destination, stamp)
        stem = destination.name
        return {
            "artifact_ref": f"artifact:render3d:{RENDERER_ID}@{RENDERER_VERSION}:{stem}",
            "status": "completed",
            "warnings": _scene_omission_warnings(result.bundle),
        }

    def discover_scene_sources(self) -> tuple[Path, ...]:
        """Project roots under artifacts/{3d_source,solids}/*, else the
        read-only compiler outputs root as fallback."""

        artifacts = (self.root / "artifacts").resolve()
        found: list[Path] = []
        for folder in SOURCE_DIRS:
            parent = _resolved_under_artifacts(artifacts / folder, artifacts)
            if parent is None or not parent.is_dir():
                continue
            try:
                children = sorted(parent.iterdir(), key=lambda item: item.name)
            except OSError:
                continue
            for child in children:
                if not child.is_dir():
                    continue
                safe = _resolved_under_artifacts(child, artifacts)
                if safe is None:
                    continue
                if (safe / SOURCE_MARKER).is_file():
                    found.append(safe)
        found.sort(key=lambda item: item.name)
        if not found:
            fallback = self._outputs_source()
            if fallback is not None:
                return (fallback,)
        return tuple(found)

    def resolve_object_ref(self, descriptor: Mapping[str, Any]) -> tuple[str, str] | None:
        """Exact ledger mapping only. Never infer an id from marks or nearby text."""

        record = self._canonical_record(descriptor)
        if record is None:
            return None
        collected: dict[str, set[str]] = {name: set() for name in OBJECT_ID_PROPERTIES}
        _collect_property_ids(record, collected)
        _collect_scope_ids(getattr(record, "scope", None), collected)
        _collect_trace_ids(self._trace_fact_values(record), collected)
        usable = {
            name: {item for item in values if _usable_object_id(item)}
            for name, values in collected.items()
        }
        if any(len(values) > 1 for values in usable.values()):
            return None
        for name in OBJECT_ID_PROPERTIES:
            if usable[name]:
                return name, next(iter(usable[name]))
        return None

    def resolve_3d_source(self, descriptor: Mapping[str, Any]) -> Path | None:
        """First existing 3D project tree keyed by the object's drawing/sheet/region;
        falls back to the read-only compiler outputs root when artifacts/ has none."""

        artifacts = (self.root / "artifacts").resolve()
        for candidate in self._candidate_source_paths(descriptor):
            safe = _resolved_under_artifacts(candidate, artifacts)
            if safe is not None and (safe / SOURCE_MARKER).is_file():
                return safe
        return self._outputs_source()

    def _outputs_source(self) -> Path | None:
        """Compiler outputs root as a read-only 3D source, or None.

        The root was validated by set_compiler_outputs_ref; renders only read
        from it (bundles still land under runtime artifacts/render3d). The
        source marker must resolve strictly inside the root so a symlinked
        tree cannot walk reads out of the recorded outputs directory.
        """

        raw = self.outputs_root
        if not raw:
            return None
        try:
            root = Path(raw).expanduser().resolve()
        except (OSError, RuntimeError):
            return None
        if not root.is_dir():
            return None
        marker = _resolved_within(root / SOURCE_MARKER, root)
        if marker is None or not marker.is_file():
            return None
        return root

    def artifact_index(self, artifact_ref: str) -> Path | None:
        prefix = f"artifact:render3d:{RENDERER_ID}@{RENDERER_VERSION}:"
        if not str(artifact_ref).startswith(prefix):
            return None
        stem = str(artifact_ref)[len(prefix):]
        if not stem or not _usable_scope_token(stem):
            return None
        path = self.root / "artifacts" / RENDER_DIR / stem / "3D_Shower" / "index.html"
        return path if path.is_file() else None

    def _candidate_source_paths(self, descriptor: Mapping[str, Any]) -> tuple[Path, ...]:
        artifacts = (self.root / "artifacts").resolve()
        tokens = _scope_tokens(self._object_scope(descriptor))
        paths: list[Path] = []
        for folder in SOURCE_DIRS:
            for token in tokens:
                if not _usable_scope_token(token):
                    continue
                safe = _resolved_under_artifacts(artifacts / folder / token, artifacts)
                if safe is not None:
                    paths.append(safe)
        for folder in SOURCE_DIRS:
            fallback = _resolved_under_artifacts(artifacts / folder, artifacts)
            if fallback is not None:
                paths.append(fallback)
        return tuple(dict.fromkeys(paths))

    def _canonical_record(self, descriptor: Mapping[str, Any]) -> Any | None:
        revision = str(descriptor.get("object_revision_ref") or "")
        if not revision or self.view_service is None:
            return None
        try:
            return self.view_service.canonical_record(revision)
        except LookupError:
            return None

    def _object_scope(self, descriptor: Mapping[str, Any]) -> Any | None:
        record = self._canonical_record(descriptor)
        if record is None:
            return None
        return getattr(record, "scope", None)

    def _trace_fact_values(self, record: Any) -> tuple[Any, ...]:
        if self.view_service is None or self.view_service.ground_store is None:
            return ()
        wanted: set[str] = set()
        for prop in getattr(record, "properties", ()) or ():
            wanted.update(str(item) for item in getattr(prop, "evidence_refs", ()) or ())
        ledger = self.view_service.ledger_store
        binding_refs = set(getattr(record, "geometry_binding_refs", ()) or ())
        if ledger is not None and binding_refs:
            for item in ledger.iter_records():
                if not isinstance(item, GeometryBinding):
                    continue
                if str(item.to_record()["record_id"]) in binding_refs:
                    wanted.update(item.geometry_fact_refs)
        values: list[Any] = []
        for fact in self.view_service.ground_store.iter_records():
            ref = str(fact.to_record()["record_id"])
            if ref in wanted:
                values.append(getattr(fact, "value", None))
        return tuple(values)

    def _bundle_root(self, descriptor: Mapping[str, Any], format: str) -> Path | None:
        revision = str(descriptor.get("object_revision_ref") or "object")
        stem = "-".join((
            _safe_token(revision),
            str(descriptor.get("dimension") or "3d").casefold(),
            format,
        ))
        if not _usable_scope_token(stem):
            return None
        artifacts = (self.root / "artifacts").resolve()
        return _resolved_under_artifacts(artifacts / RENDER_DIR / stem, artifacts)

    def _scene_bundle_root(self, scene_scope: str, format: str) -> Path | None:
        stem = "-".join(("scene", _safe_token(scene_scope), format))
        if not _usable_scope_token(stem):
            return None
        artifacts = (self.root / "artifacts").resolve()
        return _resolved_under_artifacts(artifacts / RENDER_DIR / stem, artifacts)


class CompositeViewRenderer:
    """Dispatch view.render.request by dimension; other formats stay unsupported."""

    def __init__(self, two_d: Any, three_d: Any) -> None:
        self.two_d = two_d
        self.three_d = three_d

    def request(
        self, *, request_kind: str, descriptor: Mapping[str, Any], format: str
    ) -> Mapping[str, Any]:
        dimension = str(descriptor.get("dimension") or "").casefold()
        if dimension == "2d":
            return self.two_d.request(
                request_kind=request_kind, descriptor=descriptor, format=format,
            )
        if dimension == "3d":
            return self.three_d.request(
                request_kind=request_kind, descriptor=descriptor, format=format,
            )
        return _unsupported(
            str(request_kind or ""),
            descriptor,
            str(format or ""),
            "view renderer handles only dimension=2d or dimension=3d",
        )

    def request_scene(self, request: Mapping[str, Any]) -> Mapping[str, Any]:
        return self.three_d.request_scene(request)


def _collect_property_ids(record: Any, collected: dict[str, set[str]]) -> None:
    for prop in getattr(record, "properties", ()) or ():
        name = str(getattr(prop, "property_name", "") or "")
        name = OBJECT_ID_PROPERTY_ALIASES.get(name, name)
        value = getattr(prop, "value", None)
        if name in collected:
            text = _id_text(value)
            if text:
                collected[name].add(text)
        if isinstance(value, Mapping):
            for key in (*OBJECT_ID_PROPERTIES, *OBJECT_ID_PROPERTY_ALIASES):
                text = _id_text(value.get(key))
                if text:
                    collected[OBJECT_ID_PROPERTY_ALIASES.get(key, key)].add(text)


def _collect_scope_ids(scope: Any, collected: dict[str, set[str]]) -> None:
    if scope is None:
        return
    for raw in (
        getattr(scope, "drawing_ref", None),
        getattr(scope, "sheet_ref", None),
        getattr(scope, "region_ref", None),
        getattr(scope, "building_ref", None),
    ):
        text = str(raw or "").strip()
        if not text:
            continue
        for prefix, name in _SCOPE_PREFIXES:
            if text.startswith(prefix):
                collected[name].add(text)
                break


def _collect_trace_ids(values: tuple[Any, ...], collected: dict[str, set[str]]) -> None:
    for value in values:
        if not isinstance(value, Mapping):
            continue
        for key in (*OBJECT_ID_PROPERTIES, *OBJECT_ID_PROPERTY_ALIASES):
            text = _id_text(value.get(key))
            if text:
                collected[OBJECT_ID_PROPERTY_ALIASES.get(key, key)].add(text)


def _id_text(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    return ""


def _usable_scope_token(token: str) -> bool:
    """Reject tokens that can escape artifacts/ when joined as a path segment."""

    if not token or ".." in token:
        return False
    if "/" in token or "\\" in token:
        return False
    parsed = Path(token)
    if parsed.is_absolute() or parsed.anchor:
        return False
    if any(part in {"", ".", ".."} for part in parsed.parts):
        return False
    return True


def _sources_stamp(sources: tuple[Path, ...]) -> str:
    digest = hashlib.sha256()
    for root in sources:
        for relative in SCENE_INPUT_STAMP_PATHS:
            path = root / relative
            if path.is_file():
                digest.update(relative.as_posix().encode("utf-8"))
                digest.update(path.read_bytes())
    return digest.hexdigest()


def _write_input_stamp(destination: Path, stamp: str) -> None:
    path = destination / "3D_Shower" / "input_stamp.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"input_stamp": stamp}, ensure_ascii=False, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _reusable_scene_package(
    destination: Path, stamp: str, token: str
) -> dict[str, Any] | None:
    index = destination / "3D_Shower" / "index.html"
    stamp_path = destination / "3D_Shower" / "input_stamp.json"
    manifest_path = destination / "3D_Shower" / "manifest.json"
    if not index.is_file() or not stamp_path.is_file() or not manifest_path.is_file():
        return None
    try:
        recorded = json.loads(stamp_path.read_text(encoding="utf-8"))
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(recorded, Mapping) or recorded.get("input_stamp") != stamp:
        return None
    scopes = [
        str(item.get("scope") or "")
        for item in (manifest.get("scenes") or ())
        if isinstance(item, Mapping)
    ]
    wanted = canonical_scene_scope(token)
    if wanted not in scopes and token not in scopes:
        return None
    return {
        "artifact_ref": f"artifact:render3d:{RENDERER_ID}@{RENDERER_VERSION}:{destination.name}",
        "status": "completed",
        "warnings": ("cache_reuse",),
    }


def _path_like_scope_token(token: str) -> bool:
    text = str(token or "")
    if not text:
        return False
    if ".." in text or "/" in text or "\\" in text:
        return True
    parsed = Path(text)
    return bool(parsed.is_absolute() or parsed.anchor)


def _scene_omission_warnings(bundle: Any) -> tuple[str, ...]:
    warnings: list[str] = []
    seen: set[str] = set()
    for item in getattr(bundle, "omissions", ()) or ():
        reason = str(getattr(item, "reason", "") or "").strip()
        if reason not in {"scope_empty", "storey_absent"}:
            continue
        detail = str(getattr(item, "detail", "") or "").strip()
        warning = f"{reason}:{detail}" if detail else f"{reason}:"
        if warning in seen:
            continue
        seen.add(warning)
        warnings.append(warning)
    return tuple(warnings)


def _usable_object_id(value: str) -> bool:
    return _usable_scope_token(value)


def _resolved_under_artifacts(path: Path, artifacts: Path) -> Path | None:
    return _resolved_within(path, artifacts)


def _resolved_within(path: Path, root: Path) -> Path | None:
    """Resolve ``path`` and require it to sit strictly inside ``root``."""

    try:
        resolved = path.resolve()
        base = root.resolve()
    except (OSError, RuntimeError):
        return None
    if resolved == base or not resolved.is_relative_to(base):
        return None
    return resolved


def _scope_tokens(scope: Any | None) -> tuple[str, ...]:
    if scope is None:
        return ()
    raw_values = (
        getattr(scope, "drawing_ref", None),
        getattr(scope, "sheet_ref", None),
        getattr(scope, "region_ref", None),
        getattr(scope, "building_ref", None),
    )
    tokens: list[str] = []
    for raw in raw_values:
        text = str(raw or "").strip()
        if not text:
            continue
        candidates = [text, text.replace(":", "-")]
        if ":" in text:
            candidates.append(text.rsplit(":", 1)[-1])
        for token in candidates:
            token = token.strip()
            if _usable_scope_token(token):
                tokens.append(token)
    return tuple(dict.fromkeys(tokens))


def _safe_token(value: str) -> str:
    text = _SAFE_TOKEN.sub("-", value).strip("-")
    return text or "object"


__all__ = [
    "RENDER_FORMAT",
    "RENDERER_ID",
    "RENDERER_VERSION",
    "CompositeViewRenderer",
    "Shower3DRenderer",
]
