"""Runtime scene service behind ``view.render.scene``: assembles the cards at request time, caches
the package by input hash and builds in the background when it takes long.

Input hash (``input_stamp``): this package's code, the card sources present (a new ``beams.py``
changes it), the sheet tokens and reader versions behind the column/slab extractors and the
skeleton, and the stored wall recognition rows. The package hash adds the project's review
findings (``findings.py``: they are attached when the package is written, the assembly is reused).
A package whose ``input_stamp.json`` carries the hash and whose manifest has the scope is reused.
Otherwise one background job per (destination, hash) assembles and writes into a sibling folder
that replaces the destination when done; the request waits up to ``wait_s`` and answers
``completed``, or ``queued`` while the job runs.

``request`` returns None when runtime assembly does not apply (no compiler sheets, switched off
with ``CDM_IR_SCENE3D=0``, or the assembly drew nothing): the caller keeps the compile-time path.
Compile-time artifacts are never written.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

from .cards import CARD_VERSION
from .context import AssemblyContext, digest, rows_digest
from .registry import SOURCES, source_digest

logger = logging.getLogger(__name__)

ASSEMBLY_VERSION = "scene3d-assembly/1"
STAMP_PREFIX = "scene3d/1:"
ENV_SWITCH = "CDM_IR_SCENE3D"
WAIT_S = 15.0
RENDERER_ID = "shower-3d"
RENDERER_VERSION = "1.0.0"
_CODE_FILES = ("cards.py", "context.py", "registry.py", "junctions.py", "scene.py", "service.py", "assemble.py", "findings.py",
               "sources/_convert.py", "sources/foundations.py")


@dataclass
class _Job:
    stamp: str
    destination: Path
    done: threading.Event = field(default_factory=threading.Event)
    result: dict[str, Any] | None = None
    error: str | None = None
    empty: bool = False
    started: float = field(default_factory=time.monotonic)
    assembly_stamp: str = ""
    findings: tuple[dict[str, Any], ...] = ()


_JOBS: dict[tuple[str, str], _Job] = {}
_EMPTY: set[str] = set()
_ASSEMBLED: dict[str, Any] = {}
_LOCK = threading.Lock()
_ASSEMBLY_LOCK = threading.Lock()


def enabled() -> bool:
    return os.environ.get(ENV_SWITCH, "1").strip().lower() not in ("0", "false", "off", "no")


def code_digest() -> str:
    here = Path(__file__).resolve().parent
    h = hashlib.sha256()
    for name in _CODE_FILES:
        path = here / name
        if path.is_file():
            h.update(name.encode())
            h.update(path.read_bytes())
    return h.hexdigest()[:16]


class RuntimeSceneService:
    def __init__(
        self,
        *,
        project_ref: str,
        outputs_root: str | Path | None,
        overlay_factory: Callable[[], Any] | None = None,
        wait_s: float = WAIT_S,
        port_factory: Callable[[], Any] | None = None,
        context_factory: Callable[[Any, Any], AssemblyContext] | None = None,
        findings_root: Callable[[Path], Path | None] | None = None,
    ) -> None:
        self.project_ref = project_ref
        self.outputs_root = outputs_root
        self.overlay_factory = overlay_factory
        self.wait_s = wait_s
        self._port_factory = port_factory
        self._context_factory = context_factory
        self._findings_root = findings_root

    def findings(self, destination: Path) -> list[dict[str, Any]]:
        """The project's review findings (``findings.load_findings``) for a render destination;
        the project folder is ``findings_root(destination)``, by default the nearest ancestor with
        a ``review`` folder."""

        from .findings import load_findings, project_root

        try:
            root = (self._findings_root or project_root)(destination)
            return load_findings(root)
        except Exception:  # noqa: BLE001 - the scene is drawn without findings
            logger.warning("scene3d: review findings unavailable", exc_info=True)
            return []

    # ------------------------------------------------------------ inputs

    def port(self) -> Any | None:
        if self._port_factory is not None:
            return self._port_factory()
        if not self.outputs_root:
            return None
        from cdm_ir.capabilities.sheet_entities import CompilerSheetEntityPort

        port = CompilerSheetEntityPort(self.outputs_root)
        try:
            return port if port.drawing_ids() else None
        except Exception:  # noqa: BLE001 - no readable sheets: the compile-time path answers
            return None

    def overlay(self) -> Any | None:
        if self.overlay_factory is None:
            return None
        try:
            return self.overlay_factory()
        except Exception:  # noqa: BLE001 - walls are left out, the rest assembles
            logger.warning("scene3d: assist overlay unavailable", exc_info=True)
            return None

    def input_stamp(self, port: Any, overlay: Any) -> str:
        from cdm_ir.capabilities.column_slab_tools import _port_state
        from cdm_ir.capabilities.member_recognition import task_rows
        from cdm_ir.disciplines.structure.extractors.readers.skeleton import skeleton_cache_key

        from .context import LEVEL_ALIAS_TASK
        from .sources.walls import TASK_ID

        parts = {
            "assembly": ASSEMBLY_VERSION, "cards": CARD_VERSION, "code": code_digest(),
            "sources": {name: source_digest(name) for name in SOURCES},
            "port": repr(_port_state(port)), "skeleton": repr(skeleton_cache_key(port)),
            "walls": rows_digest(task_rows(overlay, TASK_ID, self.project_ref)) if overlay is not None else "",
            "level_alias": rows_digest(task_rows(overlay, LEVEL_ALIAS_TASK, self.project_ref)) if overlay is not None else "",
            "project": self.project_ref,
        }
        return STAMP_PREFIX + digest(parts)[:32]

    def context(self, port: Any, overlay: Any) -> AssemblyContext:
        if self._context_factory is not None:
            return self._context_factory(port, overlay)
        from cdm_ir.capabilities.skeleton_tools import project_set

        return AssemblyContext(project_ref=self.project_ref, port=port, skeleton=project_set(port).skeleton, overlay=overlay)

    # ------------------------------------------------------------ requests

    def request(self, scope_token: str, destination: Path) -> dict[str, Any] | None:
        if not enabled():
            return None
        port = self.port()
        if port is None:
            return None
        overlay = self.overlay()
        assembly_stamp = self.input_stamp(port, overlay)
        if assembly_stamp in _EMPTY:
            return None
        records = self.findings(destination)
        from .findings import findings_digest

        stamp = f"{assembly_stamp}+review:{findings_digest(records)}" if records else assembly_stamp
        reused = reusable(destination, stamp, scope_token)
        if reused is not None:
            return reused
        key = (str(destination), stamp)
        with _LOCK:
            job = _JOBS.get(key)
            if job is None or (job.done.is_set() and (job.error or not destination.joinpath("3D_Shower", "index.html").is_file())):
                job = _Job(stamp, destination, assembly_stamp=assembly_stamp, findings=tuple(records))
                _JOBS[key] = job
                thread = threading.Thread(target=self._run, args=(job, port, overlay, scope_token), name=f"scene3d-{destination.name}", daemon=True)
                thread.start()
        job.done.wait(self.wait_s)
        if not job.done.is_set():
            waited = time.monotonic() - job.started
            return {"artifact_ref": artifact_ref(destination), "status": "queued",
                    "warnings": [f"scene_building:后台组装中，已用 {waited:.0f} 秒，稍后再取同一范围"]}
        if job.empty:
            return None
        if job.error:
            return {"artifact_ref": "", "status": "unavailable", "warnings": [f"scene3d assembly failed: {job.error}"]}
        return {"artifact_ref": artifact_ref(destination), "status": "completed", "warnings": list((job.result or {}).get("warnings") or ())}

    def _run(self, job: _Job, port: Any, overlay: Any, scope_token: str) -> None:
        try:
            assembly_stamp = job.assembly_stamp or job.stamp
            built = self.assembled(assembly_stamp, port, overlay)
            if not built["objects"]:
                job.empty = True
                _EMPTY.add(assembly_stamp)
                return
            job.result = publish(built, scope_token, job.destination, job.stamp, self.project_ref,
                                 findings=job.findings, sheet_of=_sheet_loader(port))
        except Exception as exc:  # noqa: BLE001 - reported as unavailable, never raised into the tool
            logger.exception("scene3d assembly failed")
            job.error = f"{type(exc).__name__}: {exc}"[:400]
        finally:
            job.done.set()

    def assembled(self, stamp: str, port: Any, overlay: Any) -> dict[str, Any]:
        """Cards, junctions and scene objects for ``stamp`` (built once per process)."""

        with _ASSEMBLY_LOCK:
            found = _ASSEMBLED.get(stamp)
            if found is not None:
                return found
            from .assemble import assemble

            ctx = self.context(port, overlay)
            found = assemble(ctx, project_ref=scene_project_ref(self.outputs_root, self.project_ref))
            _ASSEMBLED.clear()
            _ASSEMBLED[stamp] = found
            return found


def scene_project_ref(outputs_root: Any, project_ref: str) -> str:
    """The scene's project token: the project id without the ``project:`` prefix."""

    text = str(project_ref or "")
    return text.split(":", 1)[1] if text.startswith("project:") else (text or Path(str(outputs_root)).name)


def artifact_ref(destination: Path) -> str:
    return f"artifact:render3d:{RENDERER_ID}@{RENDERER_VERSION}:{destination.name}"


def reusable(destination: Path, stamp: str, scope_token: str) -> dict[str, Any] | None:
    from cdm_ir.preview.shower3d_scope import canonical_scene_scope

    root = destination / "3D_Shower"
    try:
        recorded = json.loads((root / "input_stamp.json").read_text(encoding="utf-8"))
        manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not (root / "index.html").is_file() or not isinstance(recorded, Mapping) or recorded.get("input_stamp") != stamp:
        return None
    scopes = {str(item.get("scope") or "") for item in manifest.get("scenes") or () if isinstance(item, Mapping)}
    if canonical_scene_scope(scope_token) not in scopes and scope_token not in scopes:
        return None
    return {"artifact_ref": artifact_ref(destination), "status": "completed", "warnings": ["cache_reuse"]}


def _sheet_loader(port: Any) -> Callable[[str], Any]:
    def load(drawing_id: str) -> Any:
        from cdm_ir.disciplines.structure.extractors.readers.entities import load_sheet

        return load_sheet(port, drawing_id)

    return load


def publish(built: Mapping[str, Any], scope_token: str, destination: Path, stamp: str, project_ref: str, *,
            findings: Any = (), sheet_of: Callable[[str], Any] | None = None) -> dict[str, Any]:
    """Write into a sibling folder, then swap it in for ``destination``. ``findings``
    (``findings.load_findings``) are attached to the components here (``findings.attach``, source
    entity boxes through ``sheet_of``) and every scene lists them."""

    from .findings import attach, sheet_boxes
    from .scene import with_findings, write_package

    objects, scene_findings = built["objects"], None
    if findings:
        scene_findings, per_component = attach(list(findings), built["assembly"].instances.values(),
                                               sheet_boxes(sheet_of) if sheet_of is not None else None)
        objects = with_findings(objects, per_component)
    staging = destination.with_name(f"{destination.name}.building-{os.getpid()}-{threading.get_ident()}")
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    try:
        result = write_package(objects, built["vertical"], built["project_ref"], scope_token, staging,
                               stamp=stamp, cards_payload=built["payload"], review_findings=scene_findings)
        old = destination.with_name(f"{destination.name}.old-{os.getpid()}-{threading.get_ident()}")
        if destination.exists():
            destination.rename(old)
        staging.rename(destination)
        if old.exists():
            shutil.rmtree(old, ignore_errors=True)
        return result
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
