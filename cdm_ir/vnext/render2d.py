"""Server-side 2D_shower renderer for view.render.request.

The LLM passes only schema refs (object_revision_ref / dimension / format).
This adapter resolves a working-set JSON from the project tree and writes a PNG
under artifacts/render2d/. The tool result carries artifact_ref only — never
paths, bytes, or base64.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Mapping

from cdm_ir.kernel import canonical_hash


RENDERER_ID = "shower-2d"
RENDERER_VERSION = "1.0.0"
WORKING_SET_DIR = "working_set"
GEOMETRY_DIR = "geometry"
RENDER_DIR = "render2d"
# Align with preview.frame.DEFAULT_SHEET_DPI / DISPLAY_SHEET_DPI.
# Client dpi=96 is lifted to this raster by preview.hit_index.raster_dpi.
HARNESS_DPI = 600
_SAFE_TOKEN = re.compile(r"[^A-Za-z0-9._-]+")


def _import_shower():
    """Lazy import so missing matplotlib becomes a controlled status."""

    from cdm_ir.preview.shower import render_working_set

    return render_working_set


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


class Shower2DRenderer:
    """DeterministicArtifactRenderer backed by 2D_shower working-set paint."""

    def __init__(self, layout: Any, *, view_service: Any | None = None) -> None:
        self.layout = layout
        self.view_service = view_service

    @property
    def root(self) -> Path:
        return Path(self.layout.root)

    def request(
        self, *, request_kind: str, descriptor: Mapping[str, Any], format: str
    ) -> Mapping[str, Any]:
        kind = str(request_kind or "")
        fmt = str(format or "").casefold()
        dimension = str(descriptor.get("dimension") or "").casefold()
        if kind != "render" or dimension != "2d" or fmt != "png":
            return _unsupported(
                kind, descriptor, fmt,
                "2D_shower renders only request_kind=render dimension=2d format=png",
            )
        try:
            render_working_set = _import_shower()
        except ImportError as error:
            return _controlled(
                status="renderer_unavailable",
                warning=f"renderer_unavailable: {error}",
            )
        source = self.resolve_working_set(descriptor)
        if source is None:
            return _controlled(
                status="unavailable",
                warning="no renderable working-set source for the requested drawing/sheet scope",
            )
        try:
            payload = json.loads(source.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            return _controlled(
                status="unavailable",
                warning=f"working-set source is not readable: {error}",
            )
        if not _is_working_set(payload):
            return _controlled(
                status="unavailable",
                warning="working-set source is not a renderable geometry object",
            )
        destination = self._png_path(descriptor, fmt)
        destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            render_working_set(payload, destination, dpi=HARNESS_DPI)
        except Exception as error:  # noqa: BLE001 — harness must not raise to the LLM
            if destination.is_file():
                destination.unlink()
            return _controlled(
                status="unavailable",
                warning=f"2D_shower render failed: {type(error).__name__}: {error}",
            )
        if not destination.is_file() or destination.stat().st_size <= 0:
            return _controlled(
                status="unavailable",
                warning="2D_shower did not write a PNG artifact",
            )
        stem = destination.stem
        return {
            "artifact_ref": f"artifact:render2d:{RENDERER_ID}@{RENDERER_VERSION}:{stem}",
            "status": "completed",
            "warnings": (),
        }

    def resolve_working_set(self, descriptor: Mapping[str, Any]) -> Path | None:
        """First existing working-set JSON keyed by the object's drawing/sheet."""

        artifacts = (self.root / "artifacts").resolve()
        for candidate in self._candidate_paths(descriptor):
            safe = _resolved_under_artifacts(candidate, artifacts)
            if safe is not None and safe.is_file():
                return safe
        return None

    def artifact_png(self, artifact_ref: str) -> Path | None:
        prefix = f"artifact:render2d:{RENDERER_ID}@{RENDERER_VERSION}:"
        if not str(artifact_ref).startswith(prefix):
            return None
        stem = str(artifact_ref)[len(prefix):]
        if not stem or "/" in stem or "\\" in stem:
            return None
        path = self.root / "artifacts" / RENDER_DIR / f"{stem}.png"
        return path if path.is_file() else None

    def _candidate_paths(self, descriptor: Mapping[str, Any]) -> tuple[Path, ...]:
        artifacts = (self.root / "artifacts").resolve()
        tokens = _scope_tokens(self._object_scope(descriptor))
        paths: list[Path] = []
        for folder in (WORKING_SET_DIR, GEOMETRY_DIR):
            for token in tokens:
                if not _usable_scope_token(token):
                    continue
                safe = _resolved_under_artifacts(
                    artifacts / folder / f"{token}.json", artifacts,
                )
                if safe is not None:
                    paths.append(safe)
        fallback = _resolved_under_artifacts(artifacts / "working_set.json", artifacts)
        if fallback is not None:
            paths.append(fallback)
        return tuple(dict.fromkeys(paths))

    def _object_scope(self, descriptor: Mapping[str, Any]) -> Any | None:
        revision = str(descriptor.get("object_revision_ref") or "")
        if not revision or self.view_service is None:
            return None
        try:
            record = self.view_service.canonical_record(revision)
        except LookupError:
            return None
        return getattr(record, "scope", None)

    def _png_path(self, descriptor: Mapping[str, Any], format: str) -> Path:
        revision = str(descriptor.get("object_revision_ref") or "object")
        stem = "-".join((
            _safe_token(revision),
            str(descriptor.get("dimension") or "2d").casefold(),
            format,
        ))
        return self.root / "artifacts" / RENDER_DIR / f"{stem}.png"


def _usable_scope_token(token: str) -> bool:
    """Reject tokens that can escape artifacts/ when joined as a filename."""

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


def _resolved_under_artifacts(path: Path, artifacts: Path) -> Path | None:
    try:
        resolved = path.resolve()
        root = artifacts.resolve()
    except (OSError, RuntimeError):
        return None
    if resolved == root or not resolved.is_relative_to(root):
        return None
    return resolved


def _scope_tokens(scope: Any | None) -> tuple[str, ...]:
    if scope is None:
        return ()
    raw_values = (
        getattr(scope, "drawing_ref", None),
        getattr(scope, "sheet_ref", None),
        getattr(scope, "region_ref", None),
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


def _is_working_set(payload: Any) -> bool:
    if isinstance(payload, Mapping):
        entities = payload.get("entities")
        return isinstance(entities, (list, tuple))
    return isinstance(payload, (list, tuple)) and bool(payload)


def _safe_token(value: str) -> str:
    text = _SAFE_TOKEN.sub("-", value).strip("-")
    return text or "object"


__all__ = ["RENDERER_ID", "RENDERER_VERSION", "Shower2DRenderer"]
