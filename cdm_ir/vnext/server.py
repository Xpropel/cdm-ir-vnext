"""stdlib HTTP bridge for the CDM-IR desktop shell.

Entry: python -m cdm_ir.vnext.server
"""

from __future__ import annotations

import json
import os
import queue
import re
import signal
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import parse_qs, unquote, urlparse

from cdm_ir.vnext.desktop_bridge.catalog import (
    check_token,
    list_projects,
    list_regions,
    list_sheets,
    project_root,
    readiness_3d,
    resolve_under,
)
from cdm_ir.vnext.desktop_bridge.dev_api import handle_dev_request
from cdm_ir.vnext.desktop_bridge.display import HEARTBEAT_SECONDS, DisplayHub
from cdm_ir.vnext.desktop_bridge.errors import BridgeError
from cdm_ir.vnext.desktop_bridge.hit_index import get_hit_index
from cdm_ir.vnext.desktop_bridge.render import (
    DEFAULT_DPI,
    matplotlib_available,
    render_drawing,
    resolve_media,
)
from cdm_ir.vnext.desktop_bridge.scene import (
    apply_shared_shower_readiness,
    resolve_scene_media,
)
from cdm_ir.vnext.desktop_bridge.sessions import (
    SessionHub,
    authoritative_capability_rows,
    browse_objects,
    capability_rows,
    playbook_list,
    skill_list,
)
from cdm_ir.vnext.desktop_bridge.tool_invoke import (
    authorize_tool_invoke,
    invoke_capability,
    resolve_tool_invoke_token,
)
from cdm_ir.vnext.logging_setup import (
    ClientLogSink,
    compute_metrics,
    dev_api_enabled,
    get_app_logger,
    init_logging,
    log_access,
    logging_state,
    query_logs,
    reset_component_levels,
    set_component_level,
    set_current_request_id,
)

_LOG = get_app_logger("server")

REPO_ROOT = Path(__file__).resolve().parents[2]
PREFERRED_PORT = 18765
FALLBACK_PORTS = range(18766, 18776)
CORS_ORIGIN = re.compile(r"^https?://(127\.0\.0\.1|localhost)(:\d+)?$")
SERVICE_VERSION = "1.4.0"


def _env_path(name: str, fallback: Path) -> Path:
    raw = os.environ.get(name, "").strip()
    return Path(raw).expanduser() if raw else fallback


def resolve_outputs_dir() -> Path:
    raw = (
        os.environ.get("CDM_DESKTOP_OUTPUTS_DIR", "").strip()
        or os.environ.get("CDM_DESKTOP_OUTPUTS", "").strip()
    )
    if raw:
        path = Path(raw).expanduser()
        if not path.is_dir():
            raise FileNotFoundError(
                f"CDM_DESKTOP_OUTPUTS_DIR 不是目录: {path}"
            )
        return path
    local = REPO_ROOT / "outputs"
    if local.is_dir():
        return local
    raise FileNotFoundError(
        "未找到桌面编译产物目录。请设置环境变量 CDM_DESKTOP_OUTPUTS_DIR，"
        f"或在仓库下创建 {local}"
    )


def resolve_runtime_dir() -> Path:
    raw = (
        os.environ.get("CADH_RUNTIME_DIR", "").strip()
        or os.environ.get("CDM_DESKTOP_RUNTIME_DIR", "").strip()
        or os.environ.get("CDM_IR_RUNTIME_DIR", "").strip()
    )
    if raw:
        return Path(raw).expanduser()
    return REPO_ROOT / ".runtime"


def resolve_scripted_path() -> Path:
    return _env_path(
        "CDM_DESKTOP_SCRIPTED_FIXTURE",
        REPO_ROOT / "desktop" / "fixtures" / "scripted-demo.json",
    )


def preferred_port() -> int:
    raw = (
        os.environ.get("CADH_BRIDGE_PORT", "").strip()
        or os.environ.get("CDM_DESKTOP_BRIDGE_PORT", "").strip()
    )
    if not raw:
        return PREFERRED_PORT
    return int(raw)


class BridgeApp:
    def __init__(
        self,
        *,
        outputs_dir: Path | None = None,
        runtime_dir: Path | None = None,
        scripted_path: Path | None = None,
        host: str = "127.0.0.1",
    ) -> None:
        self.host = host
        self.outputs_dir = (outputs_dir or resolve_outputs_dir()).expanduser().resolve()
        self.runtime_dir = (runtime_dir or resolve_runtime_dir()).expanduser().resolve()
        self.projects_root = self.runtime_dir / "desktop-projects"
        self.cache_root = self.runtime_dir / "desktop-cache"
        self.scripted_path = (scripted_path or resolve_scripted_path()).expanduser()
        self.projects_root.mkdir(parents=True, exist_ok=True)
        self.cache_root.mkdir(parents=True, exist_ok=True)
        init_logging(self.runtime_dir)
        self.client_log = ClientLogSink(self.runtime_dir)
        self.display = DisplayHub(
            outputs_dir=self.outputs_dir,
            cache_root=self.cache_root,
            projects_root=self.projects_root,
        )
        self.hub = SessionHub(
            outputs_dir=self.outputs_dir,
            projects_root=self.projects_root,
            scripted_path=self.scripted_path,
            display=self.display,
            cache_root=self.cache_root,
            runtime_dir=self.runtime_dir,
        )
        # Sidecar (cad-tools) reads this token once. Reuse the persisted value
        # so a Python bridge restart does not 401 a still-live dsh process.
        self.tool_invoke_token = resolve_tool_invoke_token(self.runtime_dir)
        # Cold ProjectRuntime.open + deferred building-model import take
        # minutes on real projects; dev.sh opts in so the first POST /sessions
        # after boot hits an already-warm runtime. Off by default for tests.
        if os.environ.get("CADH_PREWARM", "").strip().casefold() in {"1", "true", "yes", "on"}:
            self.hub.prewarm_projects()
        self.port = 0
        self.matplotlib = matplotlib_available()
        from cdm_ir.vnext.provider_health import ProviderHealthCache

        self.provider_health = ProviderHealthCache()

    @property
    def origin(self) -> str:
        return f"http://{self.host}:{self.port}"

    def write_port_file(self) -> Path:
        path = self.runtime_dir / "desktop-bridge.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "host": self.host,
            "port": self.port,
            "origin": self.origin,
            "pid": os.getpid(),
            "outputs_dir": str(self.outputs_dir),
            "runtime_dir": str(self.runtime_dir),
            # Same persisted token as resolve_tool_invoke_token — never rotate
            # here even if a previous desktop-bridge.json already existed.
            "tool_invoke_token": self.tool_invoke_token,
        }
        project_id = os.environ.get("CDM_DSH_PROJECT_ID", "").strip()
        if project_id:
            payload["project_id"] = project_id
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return path

    def health(self) -> dict[str, Any]:
        from cdm_ir.vnext.dsh_host import probe_dsh_host
        from cdm_ir.vnext.provider_registry import health_providers

        ok, reason = probe_dsh_host(self.hub.dsh_host())
        self.hub.kernel_fallback_reason = None if ok else reason
        return {
            "service": "cdm-ir-desktop-bridge",
            "version": SERVICE_VERSION,
            "python": sys.version.split()[0],
            "bind": f"{self.host}:{self.port}",
            "outputs_dir": str(self.outputs_dir),
            "runtime_dir": str(self.runtime_dir),
            "matplotlib": self.matplotlib,
            "display_subscribers": self.display.bus.total_subscribers(),
            "providers": health_providers(),
            "agent_kernel": self.hub.kernel,
            "agent_kernel_requested": getattr(self.hub, "kernel_requested", self.hub.kernel),
            "agent_kernel_fallback_reason": self.hub.kernel_fallback_reason,
            # Renderer capability probe: only servers advertising this accept
            # the X-Request-Id request header in CORS preflight, so an updated
            # renderer never breaks against an older running bridge.
            "observability": {"request_id_header": True},
        }

    def _optional_dsh(self) -> Any:
        from cdm_ir.vnext.dsh_host import DshHostClient, load_dsh_host_record

        existing = getattr(self.hub, "_dsh_host", None)
        if existing is not None:
            return existing
        if load_dsh_host_record(self.runtime_dir) is None:
            return None
        return DshHostClient(runtime_dir=self.runtime_dir, timeout=2.0)

    def _raw_provider_catalog(self) -> dict[str, Any]:
        from cdm_ir.vnext.desktop_bridge.providers_proxy import catalog_from_dsh
        from cdm_ir.vnext.dsh_host import DshHostError
        from cdm_ir.vnext.provider_registry import catalog_providers

        client = self._optional_dsh()
        if client is not None:
            try:
                return catalog_from_dsh(client)
            except DshHostError:
                pass
        return {"providers": catalog_providers(), "source": "registry"}

    def _probe_targets(self, raw: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
        from cdm_ir.vnext.provider_health import enrich_probe_targets
        from cdm_ir.vnext.provider_registry import load_provider_records

        catalog = raw if raw is not None else self._raw_provider_catalog()
        settings = list(self._settings_providers().get("providers") or [])
        return enrich_probe_targets(
            list(catalog.get("providers") or []),
            settings,
            load_provider_records(),
        )

    def _provider_catalog(self) -> dict[str, Any]:
        from cdm_ir.vnext.provider_health import filter_available, has_live_provider, overlay_health

        raw = self._raw_provider_catalog()
        source = str(raw.get("source") or "")
        catalog_rows = list(raw.get("providers") or [])
        cache = self.provider_health
        if cache.status != "ready" and not cache.by_id():
            cache.apply_local(self._probe_targets(raw))
        rows = filter_available(overlay_health(catalog_rows, cache.by_id()))
        try:
            reprobed = cache.refresh_if_stale(
                catalog_rows,
                source,
                negative=not has_live_provider(rows),
                targets=lambda: self._probe_targets(raw),
            )
        except Exception:
            _LOG.warning("provider catalog re-probe failed", exc_info=True)
            reprobed = False
        if reprobed:
            rows = filter_available(overlay_health(catalog_rows, cache.by_id()))
        return {
            "providers": rows,
            "source": raw.get("source"),
            "health_status": cache.status,
            "probed_at": cache.probed_at,
        }

    def providers_health(self, *, refresh: bool = False) -> dict[str, Any]:
        raw = self._raw_provider_catalog()
        targets = self._probe_targets(raw)
        if refresh:
            return self.provider_health.refresh(targets, source=str(raw.get("source") or ""))
        if self.provider_health.status != "ready":
            return self.provider_health.apply_local(targets)
        return self.provider_health.public_snapshot()

    def start_health_probe(self) -> None:
        def run() -> None:
            try:
                raw = self._raw_provider_catalog()
                self.provider_health.refresh(
                    self._probe_targets(raw), source=str(raw.get("source") or ""),
                )
            except Exception:
                return

        threading.Thread(target=run, name="provider-health", daemon=True).start()

    def schedule_health_probe(self) -> None:
        self.provider_health.invalidate()
        self.start_health_probe()

    def _settings_providers(self) -> dict[str, Any]:
        from cdm_ir.vnext.desktop_bridge.providers_proxy import settings_from_dsh
        from cdm_ir.vnext.dsh_host import DshHostError
        from cdm_ir.vnext.provider_registry import PROVIDERS_SCHEMA, load_provider_records, public_record

        client = self._optional_dsh()
        if client is not None:
            try:
                return settings_from_dsh(client)
            except DshHostError:
                pass
        return {
            "schema_version": PROVIDERS_SCHEMA,
            "providers": [public_record(item) for item in load_provider_records().values()],
            "source": "registry",
        }

    def _upsert_settings_provider(self, body: Any) -> dict[str, Any]:
        from cdm_ir.harness import ModelGatewayError
        from cdm_ir.vnext.desktop_bridge.providers_proxy import upsert_via_dsh
        from cdm_ir.vnext.dsh_host import DshHostError
        from cdm_ir.vnext.provider_registry import upsert_custom_provider

        payload = _object(body)
        client = self._optional_dsh()
        if client is not None:
            try:
                record = upsert_via_dsh(client, payload)
            except DshHostError:
                record = None
            except ModelGatewayError as error:
                raise BridgeError("bad_request", str(error)) from error
            else:
                self.schedule_health_probe()
                return record
        try:
            record = upsert_custom_provider(payload)
        except ModelGatewayError as error:
            raise BridgeError("bad_request", str(error)) from error
        self.schedule_health_probe()
        return record

    def _delete_settings_provider(self, provider_id: str) -> dict[str, Any]:
        from cdm_ir.harness import ModelGatewayError
        from cdm_ir.vnext.desktop_bridge.providers_proxy import delete_via_dsh
        from cdm_ir.vnext.dsh_host import DshHostError
        from cdm_ir.vnext.provider_registry import delete_custom_provider

        client = self._optional_dsh()
        if client is not None:
            try:
                deleted = delete_via_dsh(client, provider_id)
            except DshHostError:
                deleted = None
            except ModelGatewayError as error:
                if getattr(error, "provider_code", "") == "provider-unknown":
                    raise BridgeError("not_found", str(error)) from error
                raise BridgeError("bad_request", str(error)) from error
            else:
                self.schedule_health_probe()
                return deleted
        try:
            deleted = delete_custom_provider(provider_id)
        except ModelGatewayError as error:
            if getattr(error, "provider_code", "") == "provider-unknown":
                raise BridgeError("not_found", str(error)) from error
            raise BridgeError("bad_request", str(error)) from error
        self.schedule_health_probe()
        return deleted

    def _settings_credentials(self) -> dict[str, Any]:
        from cdm_ir.vnext.credentials import list_credential_slots
        from cdm_ir.vnext.provider_registry import load_provider_records

        extra: list[str] = []
        for record in load_provider_records().values():
            extra.append(str(record["id"]))
            ref = str(record.get("api_key_ref") or "")
            if ref.startswith("file:"):
                extra.append(ref[5:])
        return {"slots": list_credential_slots(extra)}

    def _save_settings_credentials(self, body: Any) -> dict[str, Any]:
        from cdm_ir.harness import ModelGatewayError
        from cdm_ir.vnext.credentials import upsert_credential_slot

        payload = _object(body)
        slot = payload.get("slot")
        api_key = payload.get("api_key")
        try:
            saved = upsert_credential_slot(str(slot or ""), str(api_key or ""))
        except ModelGatewayError as error:
            raise BridgeError("bad_request", str(error)) from error
        self.schedule_health_probe()
        return saved

    def _register_inbox(self, project_id: str, body: Any) -> dict[str, Any]:
        from cdm_ir.vnext.inbox import register_inbox_bytes

        runtime = self.hub.runtime(project_id)
        if isinstance(body, Mapping) and isinstance(body.get("_files"), Mapping):
            files = body.get("_files") or {}
            fields = body.get("_fields") if isinstance(body.get("_fields"), Mapping) else {}
            uploaded = files.get("file") or files.get("inbox")
            if not isinstance(uploaded, Mapping) or not uploaded.get("data"):
                raise BridgeError("bad_request", "multipart file is required")
            kind = str(fields.get("kind") or "").strip() or None
            record = register_inbox_bytes(
                runtime.layout,
                uploaded["data"],
                filename=str(uploaded.get("filename") or "upload.bin"),
                kind=kind,
            )
            self._schedule_plan_intake(project_id, record)
            return record
        payload = _object(body)
        if payload.get("path"):
            raise BridgeError(
                "bad_request",
                "path uploads require an allowlisted root; use multipart",
            )
        filename = str(payload.get("filename") or "note.txt")
        if "text" not in payload:
            raise BridgeError("bad_request", "inbox requires multipart file or JSON text")
        record = register_inbox_bytes(
            runtime.layout,
            str(payload.get("text") or "").encode("utf-8"),
            filename=filename,
            kind=payload.get("kind"),
        )
        self._schedule_plan_intake(project_id, record)
        return record

    def _list_inbox(self, project_id: str) -> dict[str, Any]:
        from cdm_ir.vnext.inbox import list_inbox_entries

        runtime = self.hub.runtime(project_id)
        return {"project_id": project_id, "entries": list_inbox_entries(runtime.layout)}

    def _schedule_plan_intake(self, project_id: str, record: Mapping[str, Any]) -> None:
        from cdm_ir.plan.inbox import should_auto_plan_intake

        if not should_auto_plan_intake(record):
            return
        entry_id = str(record.get("entry_id") or "")
        thread = threading.Thread(
            target=self._run_plan_intake_safe,
            args=(project_id, entry_id),
            daemon=True,
            name=f"plan-intake-{entry_id[-12:]}",
        )
        thread.start()

    def _run_plan_intake_safe(self, project_id: str, entry_id: str) -> None:
        self._run_plan_intake_and_record(project_id, entry_id)
        try:
            runtime = self.hub.runtime(project_id)
        except Exception:
            return
        self.hub._prebuild_tool_registry(project_id, runtime)

    def _run_plan_intake_and_record(self, project_id: str, entry_id: str) -> None:
        from cdm_ir.harness.contracts import StopReason

        layout = None
        try:
            runtime = self.hub.runtime(project_id)
            layout = runtime.layout
            self._record_plan_intake(layout, entry_id, "running")
            result = runtime.run_plan_intake(inbox_entry_id=entry_id or None)
        except Exception as error:
            _LOG.exception("plan intake failed project=%s entry=%s", project_id, entry_id)
            if layout is not None:
                self._record_plan_intake(
                    layout, entry_id, "failed", error=f"{type(error).__name__}: {error}",
                )
            return
        stop_reason = getattr(result, "stop_reason", None)
        if stop_reason is StopReason.COMPLETED:
            self._record_plan_intake(layout, entry_id, "completed")
            return
        reason = getattr(stop_reason, "value", None) or str(stop_reason)
        answer = str(getattr(result, "answer", "") or "").strip()
        _LOG.warning(
            "plan intake stopped project=%s entry=%s stop_reason=%s", project_id, entry_id, reason,
        )
        self._record_plan_intake(
            layout, entry_id, "failed",
            error=f"stop_reason={reason}" + (f": {answer}" if answer else ""),
        )

    def _record_plan_intake(
        self, layout: Any, entry_id: str, status: str, *, error: str | None = None,
    ) -> None:
        from cdm_ir.vnext.inbox import record_plan_intake_status

        if not entry_id:
            return
        try:
            record_plan_intake_status(layout, entry_id, status, error=error)
        except OSError:
            _LOG.warning("could not record plan intake status entry=%s", entry_id, exc_info=True)

    def _review_layout(self, project_id: str) -> tuple[Any, dict[str, Any]]:
        """Project layout plus manifest without opening (or creating) the runtime."""

        from cdm_ir.vnext.runtime import ProjectLayout

        token = check_token(project_id, kind="project_id")
        layout = ProjectLayout(resolve_under(self.projects_root, token))
        try:
            manifest = json.loads(layout.manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            manifest = {}
        return layout, manifest if isinstance(manifest, dict) else {}

    def _review_outputs_dir(self, project_id: str, manifest: Mapping[str, Any]) -> Path | None:
        ref = str(manifest.get("compiler_outputs_ref") or "").strip()
        if ref and Path(ref).is_dir():
            return Path(ref)
        try:
            return project_root(self.outputs_dir, project_id)
        except BridgeError:
            return None

    def _review_findings(self, project_id: str, query: Mapping[str, list[str]]) -> dict[str, Any]:
        from cdm_ir.review.evidence_boxes import drawing_catalog, resolve_drawing_id
        from cdm_ir.review.findings_store import ReviewFindingsStore, finding_http_row

        layout, manifest = self._review_layout(project_id)
        status = _q(query, "status").strip() or "open"
        if status not in {"open", "withdrawn", "all"}:
            raise BridgeError("bad_request", "status must be open, withdrawn, or all")
        catalog = drawing_catalog(self._review_outputs_dir(project_id, manifest))
        drawing_token = _q(query, "drawing_id").strip()
        drawing_id = None
        if drawing_token:
            drawing_id = resolve_drawing_id(catalog, drawing_token) or drawing_token
        store = ReviewFindingsStore(
            layout.review_findings,
            project_ref=str(manifest.get("project_ref") or f"project:{project_id}"),
        )
        rows = store.query(
            inbox_entry_id=_q(query, "inbox_entry_id").strip() or None,
            drawing_id=drawing_id,
            status=status,
        )
        numbers = {key: info.number for key, info in catalog.items() if info.number}
        return {
            "project_id": project_id,
            "drawing_id": drawing_id,
            "findings": [
                finding_http_row(row, drawing_id=drawing_id, drawing_numbers=numbers)
                for row in rows
            ],
        }

    def _documents(self, project_id: str) -> dict[str, Any]:
        from cdm_ir.capabilities.plan_documents_tools import documents_catalog
        from cdm_ir.capabilities.plan_tools import LayoutPlanInbox
        from cdm_ir.ground.index import GroundIndex
        from cdm_ir.kernel import RecordScope

        layout, manifest = self._review_layout(project_id)
        index = GroundIndex(layout.ground_index) if layout.ground_index.is_file() else None
        data = documents_catalog(
            LayoutPlanInbox(layout),
            index=index,
            scope=RecordScope(
                project_ref=str(manifest.get("project_ref") or f"project:{project_id}"),
            ),
            compiler_outputs_dir=self._review_outputs_dir(project_id, manifest),
        )
        data.pop("warnings", None)
        return data

    def _plan_index_scope(self, project_id: str):
        from cdm_ir.kernel import RecordScope

        runtime = self.hub.runtime(project_id)
        index = (
            runtime.ground_index() if runtime.layout.ground_index.is_file() else None
        )
        return runtime, index, RecordScope(project_ref=runtime.project_ref)

    def _list_plans(self, project_id: str) -> dict[str, Any]:
        from cdm_ir.capabilities.plan_tools import invoke_plan_tool

        _runtime, index, scope = self._plan_index_scope(project_id)
        return invoke_plan_tool("plan.list", {}, index=index, scope=scope)

    def _plan_sections(self, project_id: str, entry_id: str) -> dict[str, Any]:
        from cdm_ir.capabilities.plan_tools import invoke_plan_tool

        _runtime, index, scope = self._plan_index_scope(project_id)
        return invoke_plan_tool(
            "plan.sections",
            {"inbox_entry_id": entry_id},
            index=index,
            scope=scope,
        )

    def _plan_search(self, project_id: str, body: Any) -> dict[str, Any]:
        from cdm_ir.capabilities.plan_tools import invoke_plan_tool

        runtime, index, scope = self._plan_index_scope(project_id)
        return invoke_plan_tool(
            "plan.search", _object(body), index=index, scope=scope, plan_inbox=runtime.plan_inbox(),
        )

    def _plan_cross_check(self, project_id: str, body: Any) -> dict[str, Any]:
        from cdm_ir.capabilities.plan_tools import invoke_plan_tool

        _runtime, index, scope = self._plan_index_scope(project_id)
        return invoke_plan_tool(
            "plan.cross_check", _object(body), index=index, scope=scope,
        )

    def _list_plan_annotations(self, project_id: str) -> dict[str, Any]:
        from cdm_ir.plan.preview import list_plan_annotations

        check_token(project_id, kind="project_id")
        project_root = (self.projects_root / project_id).resolve()
        items = list_plan_annotations(project_root, project_id)
        return {"project_id": project_id, "items": items, "count": len(items)}

    def _delete_plan_annotation(self, project_id: str, stored_name: str) -> dict[str, Any]:
        check_token(project_id, kind="project_id")
        filename = stored_name.strip()
        if (
            not filename
            or not filename.casefold().endswith(".docx")
            or "/" in filename
            or "\\" in filename
            or ".." in filename
        ):
            raise BridgeError("bad_request", "无效的批注版方案文件名")
        artifact_root = (
            self.projects_root / project_id / "artifacts" / "plan-annotations"
        ).resolve()
        artifact = (artifact_root / filename).resolve()
        if artifact.parent != artifact_root or not artifact.is_file():
            raise BridgeError("not_found", "未找到对应的批注版施工方案")
        artifact.unlink()
        return {"project_id": project_id, "stored_name": filename, "deleted": True}

    def _resolve_plan_docx(
        self,
        project_id: str,
        source: str,
        entry_id: str,
        stored_name: str,
    ) -> tuple[bytes, str, str, str | None]:
        from urllib.parse import quote

        check_token(project_id, kind="project_id")
        kind = source.strip().lower()
        if kind == "annotation":
            filename = stored_name.strip()
            if (
                not filename
                or not filename.casefold().endswith(".docx")
                or "/" in filename
                or "\\" in filename
                or ".." in filename
            ):
                raise BridgeError("not_found", "批注方案文件不是有效的 DOCX")
            artifact_root = (
                self.projects_root / project_id / "artifacts" / "plan-annotations"
            ).resolve()
            artifact = (artifact_root / filename).resolve()
            if artifact.parent != artifact_root or not artifact.is_file():
                raise BridgeError("not_found", "未找到对应的批注版施工方案")
            download_url = (
                f"/api/v1/projects/{quote(project_id, safe='')}"
                f"/artifacts/plan-annotations/{quote(filename, safe='')}"
            )
            return artifact.read_bytes(), Path(filename).stem, filename, download_url
        if kind == "inbox":
            eid = entry_id.strip()
            if not eid:
                raise BridgeError("bad_request", "缺少方案 entry_id")
            runtime = self.hub.runtime(project_id)
            document = runtime.plan_inbox().get_document(eid)
            if document is None or document.suffix.casefold() != ".docx":
                raise BridgeError("not_found", "仅支持预览已入库的 DOCX 施工方案")
            filename = document.original_name or document.stored_name or f"{eid}.docx"
            title = Path(filename).stem
            download_url = (
                f"/api/v1/projects/{quote(project_id, safe='')}"
                f"/plans/download?source=inbox&id={quote(eid, safe='')}"
            )
            return document.data, title, filename, download_url
        raise BridgeError("bad_request", "source 必须是 inbox 或 annotation")

    def _plan_preview(self, project_id: str, query: Mapping[str, list[str]]) -> dict[str, Any]:
        from urllib.parse import quote
        from cdm_ir.plan.preview import parse_docx_preview

        source = _q(query, "source") or "inbox"
        entry_id = _q(query, "id")
        stored_name = _q(query, "name")
        data, title, filename, download_url = self._resolve_plan_docx(
            project_id, source, entry_id, stored_name,
        )
        qs = (
            f"source=annotation&name={quote(stored_name, safe='')}"
            if source.strip().lower() == "annotation"
            else f"source=inbox&id={quote(entry_id, safe='')}"
        )
        base = f"/api/v1/projects/{quote(project_id, safe='')}/plans/preview-media"

        def media_url_for(media_name: str) -> str:
            return f"{base}/{quote(media_name, safe='')}?{qs}"

        try:
            return parse_docx_preview(
                data,
                media_url_for=media_url_for,
                title=title,
                filename=filename,
                source=source.strip().lower(),
                download_url=download_url,
            )
        except ValueError as exc:
            raise BridgeError("bad_request", str(exc)) from exc

    def _plan_preview_media(
        self, project_id: str, media_name: str, query: Mapping[str, list[str]],
    ) -> tuple[bytes, str]:
        from cdm_ir.plan.preview import read_docx_media

        source = _q(query, "source") or "inbox"
        entry_id = _q(query, "id")
        stored_name = _q(query, "name")
        data, _title, _filename, _dl = self._resolve_plan_docx(
            project_id, source, entry_id, stored_name,
        )
        media = read_docx_media(data, media_name)
        if media is None:
            raise BridgeError("not_found", "未找到文档内嵌图片")
        return media

    def dispatch(
        self,
        method: str,
        path: str,
        query: dict[str, list[str]],
        body: Any,
        client_host: str | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> tuple[int, dict[str, Any] | bytes, str]:
        if method == "GET" and path == "/health":
            return 200, {"ok": True, "result": self.health()}, "application/json"
        if not path.startswith("/api/v1/"):
            raise BridgeError("not_found", f"unknown path: {path}")
        rest = path[len("/api/v1/"):]
        parts = [unquote(item) for item in rest.split("/") if item]
        if method == "POST" and parts == ["logs", "client"]:
            ingest = self.client_log.accept(body, client_host=client_host)
            # App-log line carries the request id (see logging_setup filter),
            # tying renderer error batches into the bridge-side story.
            _LOG.info(
                "client log batch accepted=%d dropped=%d",
                ingest["accepted"], ingest["dropped"],
            )
            return 200, {"ok": True, "result": ingest}, "application/json"
        if method == "GET" and parts == ["dev", "logs"]:
            # Same CADH_DEV_API gate as the dev test endpoints; hidden when off.
            if not dev_api_enabled():
                raise BridgeError("not_found", f"unknown path: {path}")
            return 200, {
                "ok": True,
                "result": query_logs(
                    self.runtime_dir,
                    _q(query, "component"),
                    tail=_query_int(query, "tail", 200),
                    level=_q(query, "level") or None,
                    since=_q(query, "since") or None,
                    until=_q(query, "until") or None,
                    request_id=_q(query, "request_id") or None,
                    contains=_q(query, "q") or _q(query, "contains") or None,
                ),
            }, "application/json"
        if method == "GET" and parts == ["dev", "metrics"]:
            if not dev_api_enabled():
                raise BridgeError("not_found", f"unknown path: {path}")
            metrics = compute_metrics(
                self.runtime_dir,
                window_minutes=_query_int(query, "window_minutes", 60),
            )
            metrics["logging"] = logging_state()
            return 200, {"ok": True, "result": metrics}, "application/json"
        if method == "POST" and parts == ["dev", "loglevel"]:
            # Runtime debug switch: {"component","level","ttl_minutes"?} or
            # {"reset": true}. GET-less on purpose; state shows in /dev/metrics.
            if not dev_api_enabled():
                raise BridgeError("not_found", f"unknown path: {path}")
            payload = _object(body)
            if payload.get("reset"):
                return 200, {"ok": True, "result": reset_component_levels()}, "application/json"
            changed = set_component_level(
                str(payload.get("component") or ""),
                str(payload.get("level") or ""),
                ttl_minutes=payload.get("ttl_minutes"),
            )
            return 200, {
                "ok": True,
                "result": {"changed": changed, "state": logging_state()},
            }, "application/json"
        if parts and parts[0] == "dev":
            # Remaining dev test surface (health/resolve/smoke); 404s unless
            # CADH_DEV_API=1. /dev/logs stays with the logging route above.
            return handle_dev_request(self, method, parts, query, body)
        if method == "GET" and parts == ["providers", "health"]:
            refresh = _q(query, "refresh").strip().casefold() in {"1", "true", "yes"}
            return 200, {"ok": True, "result": self.providers_health(refresh=refresh)}, "application/json"
        if method == "GET" and parts == ["providers"]:
            return 200, {"ok": True, "result": self._provider_catalog()}, "application/json"
        if method == "GET" and parts == ["settings", "credentials"]:
            return 200, {"ok": True, "result": self._settings_credentials()}, "application/json"
        if method == "POST" and parts == ["settings", "credentials"]:
            return 200, {"ok": True, "result": self._save_settings_credentials(body)}, "application/json"
        if method == "GET" and parts == ["settings", "providers"]:
            return 200, {"ok": True, "result": self._settings_providers()}, "application/json"
        if method in {"POST", "PUT"} and parts == ["settings", "providers"]:
            return 200, {"ok": True, "result": self._upsert_settings_provider(body)}, "application/json"
        if method == "DELETE" and len(parts) == 3 and parts[0] == "settings" and parts[1] == "providers":
            return 200, {"ok": True, "result": self._delete_settings_provider(parts[2])}, "application/json"
        if method == "POST" and parts == ["ui", "state"]:
            return 200, {"ok": True, "result": self.display.accept_state(_object(body))}, "application/json"
        if method == "GET" and parts == ["ui", "state"]:
            project_id = _q(query, "project_id")
            if not project_id:
                raise BridgeError("bad_request", "project_id is required")
            check_token(project_id, kind="project_id")
            return 200, {"ok": True, "result": self.display.get_state(project_id)}, "application/json"
        if method == "POST" and parts == ["ui", "ack"]:
            return 200, {"ok": True, "result": self.display.accept_ack(_object(body))}, "application/json"
        if method == "GET" and parts == ["projects"]:
            prefer = {
                path.name
                for path in self.projects_root.iterdir()
                if path.is_dir()
            } if self.projects_root.is_dir() else set()
            return 200, {
                "ok": True,
                "result": list_projects(self.outputs_dir, prefer_ids=prefer),
            }, "application/json"
        if method == "GET" and parts == ["capabilities"]:
            project_id = _q(query, "project_id")
            if not project_id:
                return 200, {"ok": True, "result": authoritative_capability_rows()}, "application/json"
            runtime = self.hub.runtime(project_id)
            return 200, {"ok": True, "result": capability_rows(runtime)}, "application/json"
        if method == "GET" and parts == ["skills"]:
            return 200, {"ok": True, "result": skill_list()}, "application/json"
        if method == "GET" and parts == ["playbooks"]:
            return 200, {"ok": True, "result": playbook_list()}, "application/json"
        if method == "POST" and parts == ["playbooks", "run"]:
            return 202, {"ok": True, "result": self.hub.run_playbook(_object(body))}, "application/json"
        if method == "POST" and parts == ["tools", "invoke"]:
            auth = authorize_tool_invoke(client_host, headers, self.tool_invoke_token)
            if auth is not None:
                return 401, {
                    "ok": False,
                    "error": {
                        "type": "BridgeError",
                        "code": "not_authorized",
                        "message": auth,
                    },
                }, "application/json"
            return 200, invoke_capability(self.hub, _object(body)), "application/json"
        if method == "GET" and parts == ["sessions"]:
            kind = _q(query, "kind") or "chat"
            project_id = _q(query, "project_id") or None
            return 200, {
                "ok": True,
                "result": self.hub.list_sessions(project_id=project_id, kind=kind),
            }, "application/json"
        if method == "POST" and parts == ["sessions"]:
            return 200, {"ok": True, "result": self.hub.create_session(_object(body))}, "application/json"
        if method == "POST" and len(parts) == 3 and parts[0] == "sessions" and parts[2] == "messages":
            payload = _object(body)
            return 202, {
                "ok": True,
                "result": self.hub.post_message(parts[1], payload),
            }, "application/json"
        if method == "POST" and len(parts) == 3 and parts[0] == "sessions" and parts[2] == "cancel":
            result = self.hub.cancel_session(parts[1])
            if result.get("error", {}).get("code") == "not_supported":
                return 200, {
                    "ok": False,
                    "error": {
                        "type": "BridgeError",
                        "code": "not_supported",
                        "message": result["error"]["message"],
                    },
                }, "application/json"
            return 200, {"ok": True, "result": result}, "application/json"
        if method == "GET" and len(parts) == 3 and parts[0] == "sessions" and parts[2] == "events":
            after = _query_int(query, "after_sequence", 0)
            return 200, {"ok": True, "result": self.hub.events(parts[1], after)}, "application/json"
        if method == "POST" and len(parts) == 3 and parts[0] == "projects" and parts[2] == "intake":
            return 200, {"ok": True, "result": self.hub.run_intake(parts[1])}, "application/json"
        if method == "GET" and len(parts) == 3 and parts[0] == "projects" and parts[2] == "inbox":
            return 200, {"ok": True, "result": self._list_inbox(parts[1])}, "application/json"
        if method == "POST" and len(parts) == 3 and parts[0] == "projects" and parts[2] == "inbox":
            return 200, {"ok": True, "result": self._register_inbox(parts[1], body)}, "application/json"
        if method == "GET" and len(parts) == 3 and parts[0] == "projects" and parts[2] == "plans":
            return 200, {"ok": True, "result": self._list_plans(parts[1])}, "application/json"
        if method == "GET" and len(parts) == 3 and parts[0] == "projects" and parts[2] == "plan-annotations":
            return 200, {"ok": True, "result": self._list_plan_annotations(parts[1])}, "application/json"
        if method == "DELETE" and len(parts) == 4 and parts[0] == "projects" and parts[2] == "plan-annotations":
            return 200, {"ok": True, "result": self._delete_plan_annotation(parts[1], parts[3])}, "application/json"
        if (
            method == "GET"
            and len(parts) == 4
            and parts[0] == "projects"
            and parts[2] == "plans"
            and parts[3] == "preview"
        ):
            return 200, {"ok": True, "result": self._plan_preview(parts[1], query)}, "application/json"
        if (
            method == "GET"
            and len(parts) == 4
            and parts[0] == "projects"
            and parts[2] == "plans"
            and parts[3] == "download"
        ):
            data, _title, _filename, _dl = self._resolve_plan_docx(
                parts[1],
                _q(query, "source") or "inbox",
                _q(query, "id"),
                _q(query, "name"),
            )
            return (
                200,
                data,
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        if (
            method == "GET"
            and len(parts) == 5
            and parts[0] == "projects"
            and parts[2] == "plans"
            and parts[3] == "preview-media"
        ):
            raw_bytes, ctype = self._plan_preview_media(parts[1], parts[4], query)
            return 200, raw_bytes, ctype
        if (
            method == "GET"
            and len(parts) == 5
            and parts[0] == "projects"
            and parts[2] == "artifacts"
            and parts[3] == "plan-annotations"
        ):
            project_id, filename = parts[1], parts[4]
            check_token(project_id, kind="project_id")
            if (
                not filename.casefold().endswith(".docx")
                or "/" in filename
                or "\\" in filename
                or ".." in filename
            ):
                raise BridgeError("not_found", "plan annotation artifact is not a DOCX")
            artifact_root = (
                self.projects_root / project_id / "artifacts" / "plan-annotations"
            ).resolve()
            artifact = (artifact_root / filename).resolve()
            if artifact.parent != artifact_root or not artifact.is_file():
                raise BridgeError("not_found", "plan annotation artifact not found")
            return (
                200,
                artifact.read_bytes(),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        if (
            method == "GET"
            and len(parts) == 5
            and parts[0] == "projects"
            and parts[2] == "plans"
            and parts[4] == "sections"
        ):
            return 200, {
                "ok": True,
                "result": self._plan_sections(parts[1], parts[3]),
            }, "application/json"
        if method == "POST" and len(parts) == 4 and parts[0] == "projects" and parts[2] == "plans" and parts[3] == "search":
            return 200, {"ok": True, "result": self._plan_search(parts[1], body)}, "application/json"
        if (
            method == "POST"
            and len(parts) == 4
            and parts[0] == "projects"
            and parts[2] == "plans"
            and parts[3] == "cross_check"
        ):
            return 200, {
                "ok": True,
                "result": self._plan_cross_check(parts[1], body),
            }, "application/json"
        if method == "GET" and len(parts) == 3 and parts[0] == "projects" and parts[2] == "llm-metrics":
            from cdm_ir.vnext.http_provider import aggregate_llm_metrics

            runtime = self.hub.runtime(parts[1])
            return 200, {"ok": True, "result": aggregate_llm_metrics(runtime.layout.root)}, "application/json"
        if (
            method == "GET"
            and len(parts) == 4
            and parts[0] == "projects"
            and parts[2] == "review"
            and parts[3] == "findings"
        ):
            return 200, {
                "ok": True,
                "result": self._review_findings(parts[1], query),
            }, "application/json"
        if method == "GET" and len(parts) == 3 and parts[0] == "projects" and parts[2] == "documents":
            return 200, {"ok": True, "result": self._documents(parts[1])}, "application/json"
        if method == "GET" and len(parts) == 2 and parts[0] == "projects":
            raise BridgeError("not_found", f"unknown path: {path}")
        if method == "GET" and len(parts) == 3 and parts[0] == "projects" and parts[2] == "sheets":
            return 200, {"ok": True, "result": list_sheets(self.outputs_dir, parts[1])}, "application/json"
        if method == "GET" and len(parts) == 3 and parts[0] == "projects" and parts[2] == "objects":
            runtime = self.hub.runtime(parts[1])
            return 200, {"ok": True, "result": browse_objects(runtime)}, "application/json"
        if method == "GET" and len(parts) == 4 and parts[0] == "projects" and parts[2] == "readiness" and parts[3] == "3d":
            artifacts_root = self.projects_root / parts[1]
            return 200, {
                "ok": True,
                "result": apply_shared_shower_readiness(
                    readiness_3d(
                        self.outputs_dir,
                        parts[1],
                        artifacts_root=artifacts_root if artifacts_root.is_dir() else None,
                    ),
                    self.outputs_dir,
                ),
            }, "application/json"
        if method == "GET" and len(parts) == 5 and parts[0] == "projects" and parts[2] == "sheets" and parts[4] == "regions":
            return 200, {
                "ok": True,
                "result": list_regions(self.outputs_dir, parts[1], parts[3]),
            }, "application/json"
        if method == "GET" and len(parts) == 5 and parts[0] == "projects" and parts[2] == "sheets" and parts[4] == "render":
            dpi = _query_int(query, "dpi", DEFAULT_DPI)
            result = render_drawing(
                outputs_dir=self.outputs_dir,
                cache_root=self.cache_root,
                project_id=parts[1],
                drawing_id=parts[3],
                kind=_q(query, "kind") or None,
                region_id=_q(query, "region_id") or None,
                dpi=dpi,
            )
            return 200, {"ok": True, "result": result}, "application/json"
        if method == "GET" and len(parts) == 5 and parts[0] == "projects" and parts[2] == "sheets" and parts[4] == "hit-index":
            dpi = _query_int(query, "dpi", DEFAULT_DPI)
            result = get_hit_index(
                outputs_dir=self.outputs_dir,
                cache_root=self.cache_root,
                project_id=parts[1],
                drawing_id=parts[3],
                kind=_q(query, "kind") or None,
                region_id=_q(query, "region_id") or None,
                dpi=dpi,
            )
            return 200, {"ok": True, "result": result}, "application/json"
        if method == "GET" and len(parts) == 4 and parts[0] == "media":
            png = resolve_media(
                outputs_dir=self.outputs_dir,
                cache_root=self.cache_root,
                project_id=parts[1],
                drawing_id=parts[2],
                filename=parts[3],
            )
            return 200, png.read_bytes(), "image/png"
        if method == "GET" and len(parts) >= 5 and parts[0] == "media" and parts[2] == "scene":
            artifacts_root = self.projects_root / parts[1]
            path, media_type = resolve_scene_media(
                outputs_dir=self.outputs_dir,
                project_id=parts[1],
                artifacts_root=artifacts_root if artifacts_root.is_dir() else None,
                stem=parts[3],
                relpath="/".join(parts[4:]),
            )
            return 200, path.read_bytes(), media_type
        raise BridgeError("not_found", f"unknown path: {path}")


def _q(query: Mapping[str, list[str]], name: str) -> str:
    values = query.get(name) or []
    return values[0] if values else ""


def _query_int(query: Mapping[str, list[str]], name: str, default: int) -> int:
    raw = _q(query, name)
    if raw in ("", None):
        return default
    try:
        return int(raw)
    except (TypeError, ValueError) as error:
        raise BridgeError("bad_request", f"{name} must be an integer") from error


def _object(body: Any) -> dict[str, Any]:
    if body is None:
        return {}
    if not isinstance(body, Mapping):
        raise BridgeError("bad_request", "JSON object body required")
    return dict(body)


def _parse_multipart(content_type: str, raw: bytes) -> dict[str, Any]:
    match = re.search(r"boundary=([^;]+)", content_type, flags=re.I)
    if match is None:
        raise BridgeError("bad_request", "multipart boundary missing")
    boundary = match.group(1).strip().strip('"')
    fields: dict[str, str] = {}
    files: dict[str, dict[str, Any]] = {}
    for part in raw.split(b"--" + boundary.encode("utf-8")):
        blob = part.strip()
        if not blob or blob == b"--":
            continue
        header_blob, sep, content = blob.partition(b"\r\n\r\n")
        if not sep:
            header_blob, sep, content = blob.partition(b"\n\n")
        if not sep:
            continue
        headers = header_blob.decode("utf-8", "replace")
        name_match = re.search(r'name="([^"]+)"', headers)
        if name_match is None:
            continue
        name = name_match.group(1)
        payload = content.rstrip(b"\r\n")
        if payload.endswith(b"--"):
            payload = payload[:-2].rstrip(b"\r\n")
        filename_match = re.search(r'filename="([^"]*)"', headers)
        if filename_match is not None:
            files[name] = {"filename": filename_match.group(1) or "upload.bin", "data": payload}
        else:
            fields[name] = payload.decode("utf-8", "replace")
    return {"_fields": fields, "_files": files}


def _cors_origin(value: str | None) -> str | None:
    origin = (value or "").strip()
    if origin and CORS_ORIGIN.match(origin):
        return origin
    return None


# Raised when the peer hangs up mid-request (renderer timeout, closed window).
# These must never reach the generic 500 path: the 500 response would log a
# second access line for the same request_id and skew /dev/metrics.
_CLIENT_DISCONNECT_ERRORS = (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)


class BridgeHandler(BaseHTTPRequestHandler):
    server_version = "CDMDesktopBridge/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        # log_error and stdlib internals land here; access lines go via log_request.
        _LOG.info("%s - %s", self.address_string(), format % args)

    def log_request(self, code: Any = "-", size: Any = "-") -> None:
        # Called once per response by send_response → structured JSONL access log.
        del size
        try:
            status = int(getattr(code, "value", code))
        except (TypeError, ValueError):
            status = 0
        started = getattr(self, "_started_at", None)
        duration_ms = (time.perf_counter() - started) * 1000.0 if started is not None else None
        # Marks that this request already has its access line, so the client
        # -disconnect path in _handle never writes a second one.
        self._access_logged = True
        log_access(
            method=str(getattr(self, "command", "") or ""),
            path=str(getattr(self, "path", "") or ""),
            status=status,
            duration_ms=duration_ms,
            request_id=getattr(self, "_active_request_id", ""),
            client=self.client_address[0] if self.client_address else "",
        )

    @property
    def app(self) -> BridgeApp:
        return self.server.app  # type: ignore[attr-defined]

    def _request_id(self) -> str:
        return self.headers.get("X-Request-Id") or str(uuid.uuid4())

    def _add_cors(self) -> None:
        origin = _cors_origin(self.headers.get("Origin"))
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Methods", "GET,POST,PUT,DELETE,OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Request-Id")
        self.send_header("Access-Control-Expose-Headers", "X-Request-Id")

    def do_OPTIONS(self) -> None:  # noqa: N802
        # Browsers strip custom headers from preflights, so mint a fresh id;
        # without this the access line inherits the previous request's id on
        # a kept-alive connection, polluting request_id correlation.
        self._started_at = time.perf_counter()
        self._active_request_id = self._request_id()
        self.send_response(204)
        self._add_cors()
        # X-Request-Id is a non-simple header, so every real request triggers a
        # preflight; without Max-Age browsers cache it for only ~5s, nearly
        # doubling bridge traffic. 600s is Chrome's cap.
        self.send_header("Access-Control-Max-Age", "600")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        self._handle("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._handle("POST")

    def do_PUT(self) -> None:  # noqa: N802
        self._handle("PUT")

    def do_DELETE(self) -> None:  # noqa: N802
        self._handle("DELETE")

    def _read_body(self) -> Any:
        raw_length = self.headers.get("Content-Length") or "0"
        try:
            length = int(raw_length)
        except (TypeError, ValueError) as error:
            raise BridgeError("bad_request", "Content-Length must be an integer") from error
        if length <= 0:
            return None
        content_type = str(self.headers.get("Content-Type") or "")
        limit = 64_000_000 if "multipart/form-data" in content_type.casefold() else 2_000_000
        if length > limit:
            raise BridgeError("bad_request", "request body too large")
        raw = self.rfile.read(length)
        if not raw:
            return None
        if "multipart/form-data" in content_type.casefold():
            return _parse_multipart(content_type, raw)
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise BridgeError("bad_request", f"invalid JSON: {error}") from error

    def _handle(self, method: str) -> None:
        self._started_at = time.perf_counter()
        self._access_logged = False
        request_id = self._request_id()
        self._active_request_id = request_id
        # App-log lines emitted while serving this request carry the same id
        # as the access log and the response envelope (see logging_setup).
        set_current_request_id(request_id)
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        query = parse_qs(parsed.query, keep_blank_values=False)
        if method == "GET" and path == "/api/v1/ui/events":
            self._serve_sse(query, request_id)
            return
        try:
            status, payload, content_type = self.app.dispatch(
                method, path, query, self._read_body() if method in {"POST", "PUT"} else None,
                client_host=self.client_address[0],
                headers=self.headers,
            )
            if is_raw_media_payload(payload):
                self.send_response(status)
                self._add_cors()
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("X-Request-Id", request_id)
                if content_type.startswith("image/"):
                    self.send_header("Cache-Control", "public, max-age=3600, immutable")
                if content_type.startswith("text/javascript") or content_type.startswith(
                    "text/html"
                ):
                    self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(payload)
                return
            if not isinstance(payload, Mapping):
                raise BridgeError("internal", "handler returned a non-object payload")
            envelope = dict(payload)
            envelope["request_id"] = request_id
            if "ok" not in envelope:
                envelope["ok"] = status < 400
            self._write_json(status, envelope, request_id)
        except _CLIENT_DISCONNECT_ERRORS as error:
            self._client_disconnected(method, path, error)
        except BridgeError as error:
            self._write_json(error.http_status, {
                "ok": False,
                "request_id": request_id,
                "error": {
                    "type": error.error_type,
                    "code": error.code,
                    "message": error.message,
                },
            }, request_id)
        except Exception as error:
            _LOG.exception("unhandled error handling %s %s", method, path)
            self._write_json(500, {
                "ok": False,
                "request_id": request_id,
                "error": {
                    "type": type(error).__name__,
                    "code": "internal",
                    "message": str(error),
                },
            }, request_id)

    def _client_disconnected(self, method: str, path: str, error: OSError) -> None:
        """Peer hung up: record exactly one access line, never a 500 response."""
        self.close_connection = True
        _LOG.warning(
            "client disconnected during %s %s: %s", method, path, type(error).__name__,
        )
        if getattr(self, "_access_logged", False):
            return  # send_response already logged the real status for this request
        started = getattr(self, "_started_at", None)
        self._access_logged = True
        log_access(
            method=method,
            path=str(getattr(self, "path", "") or path),
            status=499,  # nginx convention: client closed request
            duration_ms=(time.perf_counter() - started) * 1000.0 if started is not None else None,
            request_id=getattr(self, "_active_request_id", ""),
            client=self.client_address[0] if self.client_address else "",
        )

    def _write_json(self, status: int, payload: Mapping[str, Any], request_id: str) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(status)
            self._add_cors()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("X-Request-Id", request_id)
            self.end_headers()
            self.wfile.write(raw)
        except _CLIENT_DISCONNECT_ERRORS as error:
            # send_response already wrote this request's access line; swallowing
            # here keeps it the only one (no phantom 500 for the same request_id).
            self.close_connection = True
            _LOG.warning(
                "client disconnected before %s response was sent: %s",
                status,
                type(error).__name__,
            )

    def _write_sse(self, chunk: str) -> None:
        self.wfile.write(chunk.encode("utf-8"))
        self.wfile.flush()

    def _serve_sse(self, query: dict[str, list[str]], request_id: str) -> None:
        try:
            project_id = _q(query, "project_id")
            client_id = _q(query, "client_id")
            if not project_id or not client_id:
                raise BridgeError("bad_request", "project_id and client_id are required")
            check_token(project_id, kind="project_id")
            check_token(client_id, kind="client_id")
        except BridgeError as error:
            self._write_json(error.http_status, {
                "ok": False,
                "request_id": request_id,
                "error": {
                    "type": error.error_type,
                    "code": error.code,
                    "message": error.message,
                },
            }, request_id)
            return
        bus = self.app.display.bus
        subscribed = bus.subscribe(project_id, client_id)
        try:
            self.send_response(200)
            self._add_cors()
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.send_header("X-Request-Id", request_id)
            self.end_headers()
            last_ping = time.monotonic()
            while True:
                timeout = max(0.2, HEARTBEAT_SECONDS - (time.monotonic() - last_ping))
                try:
                    item = subscribed.get(timeout=min(timeout, 1.0))
                except queue.Empty:
                    if time.monotonic() - last_ping >= HEARTBEAT_SECONDS:
                        self._write_sse(": ping\n\n")
                        last_ping = time.monotonic()
                    continue
                if item is None:
                    break
                payload = json.dumps(item, ensure_ascii=False, separators=(",", ":"))
                self._write_sse(f"event: display_command\ndata: {payload}\n\n")
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError, OSError):
            return
        finally:
            bus.unsubscribe(project_id, client_id, subscribed)


class BridgeServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address: tuple[str, int], app: BridgeApp) -> None:
        self.app = app
        super().__init__(server_address, BridgeHandler)


def bind_server(app: BridgeApp, port: int | None = None) -> BridgeServer:
    host = app.host
    chosen = PREFERRED_PORT if port is None else port
    if chosen == 0:
        server = BridgeServer((host, 0), app)
        app.port = int(server.server_address[1])
        return server
    candidates = [chosen]
    if chosen == PREFERRED_PORT:
        candidates.extend(FALLBACK_PORTS)
    last: OSError | None = None
    for candidate in candidates:
        try:
            server = BridgeServer((host, candidate), app)
            app.port = int(server.server_address[1])
            return server
        except OSError as error:
            last = error
            continue
    raise BridgeError("bind_failed", f"could not bind 127.0.0.1:{chosen}-18775: {last}")


def serve(
    *,
    outputs_dir: Path | None = None,
    runtime_dir: Path | None = None,
    scripted_path: Path | None = None,
    port: int | None = None,
    write_port_file: bool = True,
) -> BridgeServer:
    app = BridgeApp(
        outputs_dir=outputs_dir,
        runtime_dir=runtime_dir,
        scripted_path=scripted_path,
    )
    server = bind_server(app, port if port is not None else preferred_port())
    app.start_health_probe()
    if write_port_file:
        path = app.write_port_file()
        print(f"desktop-bridge {app.origin}  port-file={path}", file=sys.stderr, flush=True)
    else:
        print(f"desktop-bridge {app.origin}", file=sys.stderr, flush=True)
    return server


def is_raw_media_payload(payload: Any) -> bool:
    """File bytes from /media, including whitelist .json scene/manifest files.

    API handlers return mappings. JSON media must not be wrapped as an envelope.
    """

    return isinstance(payload, (bytes, bytearray))


def main(argv: list[str] | None = None) -> int:
    del argv
    from cdm_ir.vnext.credentials import load_endpoint_environment
    from cdm_ir.vnext.runtime import close_assist_jobs, enable_assist_prewarm

    load_endpoint_environment()
    # Before serve(): the project prewarm BridgeApp starts may already submit assist jobs.
    enable_assist_prewarm()
    try:
        server = serve()
    except FileNotFoundError as error:
        print(f"outputs dir: {error}", file=sys.stderr)
        return 2
    except BridgeError as error:
        print(f"bind failed: {error.message}", file=sys.stderr)
        return 2
    signal.signal(signal.SIGTERM, _exit_on_sigterm)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("desktop-bridge stopped", file=sys.stderr)
    finally:
        server.server_close()
        close_assist_jobs()
    return 0


def _exit_on_sigterm(signum: int, _frame: Any) -> None:
    """``kill`` (dev.sh stops the bridge so) ends ``serve_forever`` through ``main``'s
    ``finally``; the default action would end the process without it."""

    raise SystemExit(128 + signum)


if __name__ == "__main__":
    raise SystemExit(main())
