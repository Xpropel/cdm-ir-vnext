"""Shared paths and flags for one CDM-IR project run."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from cdm_ir.dialects import apply_dialect_id
from cdm_ir.documents.partition import raw_libredwg_candidates

from .incremental import BuildState


PROJECT_ROOT = Path(__file__).resolve().parents[2]
WORKSPACE_FILENAME = "workspace.json"
LAYER_DIR_NAMES: dict[str, str] = {
    "contracts": "contracts",
    "artifacts": "artifacts",
    "source_libredwg": "source",
    "source_objectarx": "source-objectarx",
    "source_registry": "source-registry",
    "documents": "documents",
    "sheet_packages": "sheet-packages",
    "presenter_view": "presenter-view",
    "evidence_index": "evidence",
    "knowledge": "knowledge",
    "spatial_observations": "spatial-observations",
    "assertions": "assertions",
    "assertion_resolution": "assertion-resolution",
    "building_model": "building-model",
    "geometry": "geometry",
    "context": "context",
    "indexes": "indexes",
    "store": "store",
    "components": "components",
    "adjudication": "adjudication",
    "title_block_ladder": "components/title_block_ladder",
    "axis_extractor": "components/axis_extractor",
    "table_extractor": "components/table_extractor",
    "annotation_extractor": "components/annotation_extractor",
    "dimension_extractor": "components/dimension_extractor",
    "sheet_regions": "components/sheet_regions",
    "coverage_report": "coverage",
    "line_buckets": "components/line_buckets",
    "block_census": "components/block_census",
    "pipe_network": "components/pipe_network",
    "device_blocks": "components/device_blocks",
    "underlay_previews": "previews",
    "audit_plot_coverage": "audit",
    "assembly_index": "components/assembly_index",
    "opening_height": "components/opening_height",
}


def layer_dirs_for(destination: Path) -> dict[str, Path]:
    dirs = {key: destination / name for key, name in LAYER_DIR_NAMES.items()}
    from cdm_ir.extractors.manifests import EMBEDDED_PIPELINE_IDS

    for extractor_id in EMBEDDED_PIPELINE_IDS:
        dirs.setdefault(extractor_id, destination / "components" / extractor_id)
    return dirs


@dataclass
class RunContext:
    """Resolved inputs, layer directories, and incremental state for one run."""

    drawing: Path
    libre_input: Path
    cad_ir_input: Path
    objectarx_input: Path
    destination: Path
    building_name: str = "未命名建筑"
    use_llm: bool = True
    incremental: bool = True
    disciplines: tuple[str, ...] = ("structure",)
    default_drawing_id: str | None = None
    default_region_id: str | None = None
    dialect_id: str | None = None
    sample_drawings: dict[str, str] | None = None
    layer_dirs: dict[str, Path] = field(default_factory=dict)
    raw_libredwg: tuple[Path, ...] = ()
    state: BuildState | None = None

    def __post_init__(self) -> None:
        self.drawing = Path(self.drawing).expanduser().resolve()
        self.libre_input = Path(self.libre_input).expanduser().resolve()
        self.cad_ir_input = Path(self.cad_ir_input).expanduser().resolve()
        self.objectarx_input = Path(self.objectarx_input).expanduser().resolve()
        self.destination = Path(self.destination).expanduser().resolve()
        if not self.layer_dirs:
            self.layer_dirs = layer_dirs_for(self.destination)
        if not self.raw_libredwg:
            self.raw_libredwg = tuple(
                raw_libredwg_candidates(self.libre_input, self.cad_ir_input)
            )
        if self.state is None:
            self.state = BuildState(self.destination, enabled=self.incremental)
        if not self.dialect_id:
            stored = load_workspace_payload(self.destination)
            self.dialect_id = str(stored.get("dialect_id") or "").strip() or None
        if self.dialect_id:
            apply_dialect_id(self.dialect_id)

    @property
    def code_root(self) -> Path:
        return PROJECT_ROOT / "cdm_ir"

    @property
    def pipeline_code(self) -> tuple[Path, Path]:
        """Same two files the frozen full pipeline hashes into every L0–L8 stage."""

        return (
            self.code_root / "pipeline" / "project.py",
            self.code_root / "pipeline" / "incremental.py",
        )

    def path_for(self, key: str) -> Path | None:
        if key == "dwg":
            return self.drawing
        if key == "libre":
            return self.libre_input
        if key == "cad_ir":
            return self.cad_ir_input
        if key == "objectarx":
            return self.objectarx_input
        return self.layer_dirs.get(key)

    def input_paths(self, keys: tuple[str, ...]) -> tuple[Path, ...]:
        paths: list[Path] = []
        for key in keys:
            if key == "raw_libredwg":
                paths.extend(self.raw_libredwg)
                continue
            path = self.path_for(key)
            if path is not None:
                paths.append(path)
        return tuple(paths)

    def output_paths(self, keys: tuple[str, ...]) -> tuple[Path, ...]:
        return tuple(
            self.layer_dirs[key] for key in keys if key in self.layer_dirs
        )

    def to_workspace(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "schema_version": "0.1.0",
            "package_kind": "cdm-ir-workspace",
            "output_root": str(self.destination),
            "building_name": self.building_name,
            "use_llm": self.use_llm,
            "disciplines": list(self.disciplines),
            "paths": {
                "dwg": str(self.drawing),
                "libredwg": str(self.libre_input),
                "libredwg_cad_ir": str(self.cad_ir_input),
                "objectarx": str(self.objectarx_input),
            },
            "layer_dirs": {
                key: str(path.relative_to(self.destination))
                for key, path in self.layer_dirs.items()
            },
        }
        stored: dict[str, Any] = {}
        workspace_path = self.destination / WORKSPACE_FILENAME
        if workspace_path.is_file():
            try:
                raw = json.loads(workspace_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                raw = {}
            if isinstance(raw, Mapping):
                stored = dict(raw)
        drawing_id = self.default_drawing_id or str(stored.get("default_drawing_id") or "").strip() or None
        region_id = self.default_region_id or str(stored.get("default_region_id") or "").strip() or None
        dialect_id = self.dialect_id or str(stored.get("dialect_id") or "").strip() or None
        samples = self.sample_drawings
        if not samples and isinstance(stored.get("sample_drawings"), Mapping):
            samples = {
                str(key).strip(): str(name).strip()
                for key, name in stored["sample_drawings"].items()
                if str(key).strip() and str(name).strip()
            } or None
        if drawing_id:
            payload["default_drawing_id"] = drawing_id
        if region_id:
            payload["default_region_id"] = region_id
        if dialect_id:
            payload["dialect_id"] = dialect_id
        if samples:
            payload["sample_drawings"] = dict(samples)
        return payload


def resolve_output_root(
    *,
    project: str | None = None,
    output_root: str | Path | None = None,
    default: str | Path | None = None,
) -> Path:
    if output_root:
        return Path(output_root).expanduser().resolve()
    if project:
        return (PROJECT_ROOT / "outputs" / project).resolve()
    if default:
        return Path(default).expanduser().resolve()
    raise ValueError("需要 --project 或 --output-root")


def load_workspace_payload(output_root: str | Path) -> dict[str, Any]:
    destination = Path(output_root).expanduser().resolve()
    for name in (WORKSPACE_FILENAME, "manifest.json"):
        path = destination / name
        if not path.is_file():
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if name == WORKSPACE_FILENAME:
            return payload
        scope = payload.get("project_scope") or {}
        raw = scope.get("raw_inputs") or {}
        if raw.get("libredwg") and raw.get("libredwg_cad_ir"):
            return {
                "schema_version": "0.1.0",
                "package_kind": "cdm-ir-workspace",
                "output_root": str(destination),
                "building_name": scope.get("building_name") or "未命名建筑",
                "use_llm": bool(scope.get("llm_semantic_proposals_enabled", True)),
                "disciplines": _disciplines_from_scope(scope),
                "paths": {
                    "dwg": scope.get("input_drawing") or "",
                    "libredwg": raw.get("libredwg") or "",
                    "libredwg_cad_ir": raw.get("libredwg_cad_ir") or "",
                    "objectarx": raw.get("objectarx") or "",
                },
            }
    return {}


def _disciplines_from_scope(scope: Mapping[str, Any]) -> list[str]:
    raw = scope.get("disciplines")
    if not isinstance(raw, list) or not raw:
        legacy = scope.get("discipline")
        raw = [legacy] if legacy else []
    mapped: list[str] = []
    for item in raw:
        key = str(item or "").strip()
        if key == "structural":
            key = "structure"
        if key and key not in mapped:
            mapped.append(key)
    return mapped or ["structure"]


def context_from_output_root(
    output_root: str | Path,
    *,
    dwg_path: str | Path | None = None,
    libredwg_root: str | Path | None = None,
    libredwg_cad_ir_root: str | Path | None = None,
    objectarx_root: str | Path | None = None,
    building_name: str | None = None,
    use_llm: bool = True,
    incremental: bool = True,
    disciplines: tuple[str, ...] | None = None,
) -> RunContext:
    """Build a context from an existing project directory plus optional overrides."""

    destination = Path(output_root).expanduser().resolve()
    stored = load_workspace_payload(destination)
    paths = stored.get("paths") or {}

    def _pick(override: str | Path | None, stored_key: str) -> Path:
        if override:
            return Path(override)
        value = paths.get(stored_key)
        if value:
            resolved = Path(value).expanduser()
            if not resolved.exists():
                recovered = _recover_missing_input(resolved)
                if recovered is not None:
                    print(
                        f"notice: {stored_key} 记录路径已失效，按名回退 → {recovered}"
                    )
                    return recovered
            return resolved
        raise FileNotFoundError(
            f"{destination} 缺少 {stored_key}；请传入对应路径，或先跑一次全量以写下 workspace/manifest"
        )

    sample_raw = stored.get("sample_drawings")
    sample_drawings = (
        {
            str(key).strip(): str(name).strip()
            for key, name in sample_raw.items()
            if str(key).strip() and str(name).strip()
        }
        if isinstance(sample_raw, Mapping)
        else None
    )
    return RunContext(
        drawing=_pick(dwg_path, "dwg"),
        libre_input=_pick(libredwg_root, "libredwg"),
        cad_ir_input=_pick(libredwg_cad_ir_root, "libredwg_cad_ir"),
        objectarx_input=_pick(objectarx_root, "objectarx"),
        destination=destination,
        building_name=building_name or stored.get("building_name") or "未命名建筑",
        use_llm=use_llm,
        incremental=incremental,
        disciplines=disciplines or tuple(stored.get("disciplines") or ("structure",)),
        default_drawing_id=str(stored.get("default_drawing_id") or "").strip() or None,
        default_region_id=str(stored.get("default_region_id") or "").strip() or None,
        dialect_id=str(stored.get("dialect_id") or "").strip() or None,
        sample_drawings=sample_drawings or None,
    )


def _recover_missing_input(value: Path) -> Path | None:
    """workspace 里的绝对路径搬机/搬目录后失效时，按末级目录名在已知
    result 根下找回同名制品；找不到就交还原路径让下游报缺输入。"""

    name = value.name
    if not name:
        return None
    roots = (
        PROJECT_ROOT / "result",
        PROJECT_ROOT.parent / "result",
        PROJECT_ROOT.parent.parent / "result",
    )
    for root in roots:
        if not root.is_dir():
            continue
        direct = root / name
        if direct.exists():
            return direct.resolve()
        try:
            children = sorted(child for child in root.iterdir() if child.is_dir())
        except OSError:
            continue
        for child in children:
            candidate = child / name
            if candidate.exists():
                return candidate.resolve()
    return None


from cdm_ir.core.io import write_json  # noqa: E402（IO 收敛到 core）
