"""LLM-callable display-pilot capabilities. Executors talk only to DisplayPort.

The bridge (UiStateRegistry / SSE / render_drawing) lives in WP-2. This module
defines the injectable port, NullDisplayPort for CLI/tests, and five view-category
specs. Executors return controlled status objects and never raise to the model.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any, Protocol

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError

from cdm_ir.capabilities.envelope import UI_DATA_PROPERTIES, envelope_output_schema
from cdm_ir.capabilities.models import CapabilitySpec, ResultSizePolicy
from cdm_ir.capabilities.paging import (
    SELECTION_DEFAULT_LIMIT,
    SELECTION_MAX_LIMIT,
    limit_warnings,
    page_policy,
)
from cdm_ir.capabilities.registry import CapabilityRegistry
from cdm_ir.kernel.contracts import stable_id
from cdm_ir.preview.shower3d_scope import UI_SCENE_SCOPE_PATTERN


JSON_SCHEMA = "https://json-schema.org/draft/2020-12/schema"
VIEW_SCOPE_FIELDS = (
    "project_ref", "drawing_ref", "sheet_ref", "region_ref",
    "building_ref", "storey_ref", "discipline",
)
UI_CAPABILITY_IDS: tuple[str, ...] = (
    "ui.state.get",
    "ui.selection.resolve",
    "ui.catalog.sheets",
    "ui.catalog.regions",
    "ui.show_sheet",
    "ui.show_plan_check",
    "ui.reveal_findings",
    "ui.show_scene",
    "ui.rotate_view",
    "ui.reset_view",
    "ui.set_display_mode",
    "view.sheet.render",
)
ROTATE_ANGLES = (0, 90, 180, 270)
DISPLAY_MODES = ("shower", "interactor", "building")
DISPLAY_MODE_LABELS = {
    "shower": "展示器",
    "interactor": "交互器",
    "building": "主体模型",
}
DRAWING_TOKEN = re.compile(r"^[A-Za-z0-9._#\u4e00-\u9fff-]+$")
SCOPE_ARG_KEYS = frozenset((
    "project_ref", "drawing_ref", "sheet_ref", "region_ref",
    "building_ref", "storey_ref", "discipline",
))
STATUS_VALUES = frozenset(("ok", "accepted", "blocked", "unavailable", "unsupported"))
REASON_CODES = frozenset((
    "frontend_not_connected",
    "unknown_sheet",
    "unknown_region",
    "unknown_project",
    "scope_project_mismatch",
    "unsupported_view_mode",
    "renderer_unavailable",
    "sheet_render_failed",
    "invalid_input",
    "scope_shard_missing",
))


def _closed_schema(required: tuple[str, ...], properties: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "$schema": JSON_SCHEMA,
        "type": "object",
        "additionalProperties": False,
        "required": list(required),
        "properties": dict(properties),
    }


EMPTY_INPUT_SCHEMA = _closed_schema((), {})
REGIONS_INPUT_SCHEMA = _closed_schema(
    ("drawing_id",),
    {"drawing_id": {"type": "string", "minLength": 1}},
)
SHOW_PLAN_CHECK_INPUT_SCHEMA = _closed_schema(
    ("plan_filename",),
    {
        "plan_filename": {"type": "string", "minLength": 1},
        "scope": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "storey_id": {"type": "string"},
                "drawing_ids": {"type": "array", "items": {"type": "string"}},
                "member_ids": {"type": "array", "items": {"type": "string"}},
                "param_types": {"type": "array", "items": {"type": "string"}},
                "issue_only": {"type": "boolean"},
            },
        },
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["finding_id"],
                "properties": {
                    "finding_id": {"type": "string", "minLength": 1},
                    "note": {"type": "string"},
                },
            },
        },
    },
)
SHOW_SHEET_INPUT_SCHEMA = _closed_schema(
    ("view_mode",),
    {
        "drawing_id": {"type": "string", "minLength": 1},
        "region_id": {"type": "string", "minLength": 1},
        "view_mode": {"enum": ["2d", "3d"]},
        "render_kind": {"enum": ["working_set", "sheet"]},
        "fit": {"type": "boolean"},
    },
)
SHOW_SCENE_INPUT_SCHEMA = _closed_schema(
    ("scene_scope",),
    {
        "scene_scope": {
            "type": "string",
            "pattern": UI_SCENE_SCOPE_PATTERN,
        },
        "artifact_ref": {"type": "string", "minLength": 1},
        "fit": {"type": "boolean"},
    },
)
ROTATE_VIEW_INPUT_SCHEMA = {
    "$schema": JSON_SCHEMA,
    "type": "object",
    "additionalProperties": False,
    "minProperties": 1,
    "maxProperties": 1,
    "properties": {
        "angle": {"enum": list(ROTATE_ANGLES)},
        "delta": {"enum": [90]},
    },
}
RESET_VIEW_INPUT_SCHEMA = EMPTY_INPUT_SCHEMA
SET_DISPLAY_MODE_INPUT_SCHEMA = _closed_schema(
    ("mode",),
    {"mode": {"enum": list(DISPLAY_MODES)}},
)
RESOLVE_INPUT_SCHEMA = _closed_schema(
    (),
    {
        "handle": {"type": "string", "minLength": 1},
        # The pick context line spells the selection as "handle=… drawing_id=…",
        # so models echo both. Rejecting drawing_id burned the first resolve
        # call of every pick turn on invalid_input (and the handle-only retry
        # can land on another sheet that reuses the handle).
        "drawing_id": {"type": "string", "minLength": 1},
        "object_id": {"type": "string", "minLength": 1},
        "building_object_id": {"type": "string", "minLength": 1},
        "building_object_ids": {
            "type": "array",
            "items": {"type": "string", "minLength": 1},
        },
        "bbox": {
            "type": "object",
            "additionalProperties": False,
            "required": ["xmin", "ymin", "xmax", "ymax"],
            "properties": {
                "xmin": {"type": "number"},
                "ymin": {"type": "number"},
                "xmax": {"type": "number"},
                "ymax": {"type": "number"},
                "drawing_id": {"type": "string", "minLength": 1},
            },
        },
        "point": {
            "type": "object",
            "description": (
                "Disambiguator only. Must accompany handle, bbox, or "
                "building_object_id; a lone point is not a query."
            ),
            "additionalProperties": False,
            "required": ["x", "y"],
            "properties": {
                "x": {"type": "number"},
                "y": {"type": "number"},
            },
        },
        "limit": {
            "type": "integer",
            "minimum": 1,
            "description": (
                f"默认 {SELECTION_DEFAULT_LIMIT}，最多 {SELECTION_MAX_LIMIT}，"
                f"超出按 {SELECTION_MAX_LIMIT} 返回"
            ),
        },
    },
)
SHEET_RENDER_INPUT_SCHEMA = _closed_schema(
    ("drawing_id",),
    {
        "drawing_id": {"type": "string", "minLength": 1},
        "region_id": {"type": "string", "minLength": 1},
        "render_kind": {"enum": ["working_set", "sheet"]},
    },
)
UI_TOOL_OUTPUT_SCHEMA = {
    "$schema": JSON_SCHEMA,
    "type": "object",
    "additionalProperties": False,
    "required": [
        "capability_id", "status", "reason_code", "warnings",
        "session_ref", "request_id", "opened_refs",
    ],
    "properties": {
        "capability_id": {"type": "string", "pattern": "^(ui\\.|view\\.sheet\\.)"},
        "status": {
            "enum": ["ok", "accepted", "blocked", "unavailable", "unsupported"],
        },
        "reason_code": {"type": ["string", "null"]},
        "warnings": {"type": "array", "items": {"type": "string", "minLength": 1}},
        "session_ref": {"type": ["string", "null"]},
        "request_id": {"type": ["string", "null"]},
        "opened_refs": {
            "type": "array",
            "uniqueItems": True,
            "items": {"type": "string", "minLength": 1},
        },
        "snapshot": {"type": ["object", "null"]},
        "sheets": {"type": "array"},
        "regions": {"type": "array"},
        "command": {"type": ["object", "null"]},
        "artifact_ref": {"type": ["string", "null"]},
        "hits": {"type": "array"},
        "miss_reason": {"type": "string"},
        "truncated": {"type": "boolean"},
        "limit": {"type": "integer"},
    },
}


class DisplayPort(Protocol):
    """Injectable UI / catalog / sheet-render port. WP-2 supplies the bridge."""

    def get_state(self, project_id: str) -> Mapping[str, Any] | None:
        """Latest UiStateSnapshot for the project, or None if never reported."""

    def list_sheet_rows(self, project_id: str) -> Sequence[Mapping[str, Any]] | None:
        """Compiler sheet catalog rows, or None when the project is unknown."""

    def list_region_rows(
        self, project_id: str, drawing_id: str
    ) -> Sequence[Mapping[str, Any]] | None:
        """Working-set rows for one drawing, or None when the sheet is unknown."""

    def render_sheet(
        self,
        project_id: str,
        drawing_id: str,
        *,
        region_id: str | None,
        render_kind: str,
    ) -> Mapping[str, Any]:
        """Deterministic page/region raster. Return artifact_ref, never png_url."""

    def enqueue_show(self, command: Mapping[str, Any]) -> Mapping[str, Any]:
        """Push an authorized display_command onto the SSE bus."""

    def subscriber_count(self, project_id: str) -> int:
        """Connected EventSource count for the project."""


class NullDisplayPort:
    """CLI / unit-test port: no UI, no compiler outputs, no renderer."""

    def get_state(self, project_id: str) -> Mapping[str, Any] | None:
        del project_id
        return None

    def list_sheet_rows(self, project_id: str) -> Sequence[Mapping[str, Any]] | None:
        del project_id
        return None

    def list_region_rows(
        self, project_id: str, drawing_id: str
    ) -> Sequence[Mapping[str, Any]] | None:
        del project_id, drawing_id
        return None

    def render_sheet(
        self,
        project_id: str,
        drawing_id: str,
        *,
        region_id: str | None,
        render_kind: str,
    ) -> Mapping[str, Any]:
        del project_id, drawing_id, region_id, render_kind
        return {
            "status": "unavailable",
            "reason_code": "renderer_unavailable",
            "artifact_ref": None,
            "warnings": ["display port has no sheet renderer"],
        }

    def enqueue_show(self, command: Mapping[str, Any]) -> Mapping[str, Any]:
        del command
        return {"status": "blocked", "reason_code": "frontend_not_connected"}

    def subscriber_count(self, project_id: str) -> int:
        del project_id
        return 0


def _spec(
    capability_id: str,
    purpose: str,
    input_schema: Mapping[str, Any],
    *,
    read_only: bool,
    timeout_seconds: float,
    consumes: tuple[str, ...],
    emits: tuple[str, ...],
    failure_modes: tuple[str, ...],
    evidence_requirements: tuple[str, ...],
    derivation_outputs: tuple[str, ...],
    invalidation: tuple[str, ...],
    result_size_policy: ResultSizePolicy,
    output_schema: Mapping[str, Any] | None = None,
) -> CapabilitySpec:
    return CapabilitySpec(
        capability_id=capability_id,
        version="1.0.0",
        category="view",
        discipline="common",
        purpose=purpose,
        input_schema=input_schema,
        output_schema=output_schema or envelope_output_schema(UI_DATA_PROPERTIES),
        scopes=VIEW_SCOPE_FIELDS,
        prerequisites=("display_port",),
        consumes=consumes,
        emits=emits,
        read_only=read_only,
        deterministic=True,
        idempotent=True,
        concurrency_safe=True,
        risk="low",
        timeout_seconds=timeout_seconds,
        validators=("input_schema", "output_schema", "ui.no_media"),
        invalidation=invalidation,
        failure_modes=failure_modes,
        evidence_requirements=evidence_requirements,
        derivation_outputs=derivation_outputs,
        result_size_policy=result_size_policy,
    )


def ui_capability_specs() -> tuple[CapabilitySpec, ...]:
    from cdm_ir.capabilities.ui_reveal_findings import (
        REVEAL_DATA_PROPERTIES,
        REVEAL_FINDINGS_INPUT_SCHEMA,
    )

    # max_items counts top-level arrays (opened_refs / warnings), not "one snapshot".
    # After show_scene those arrays can be >1; 1412B payloads were failing the old max_items=1.
    state_policy = ResultSizePolicy(
        max_items=16, max_bytes=16384, overflow="truncate_with_warning",
    )
    catalog_policy = ResultSizePolicy(
        max_items=80, max_bytes=65536, overflow="truncate_with_warning",
    )
    default_policy = ResultSizePolicy()
    return (
        _spec(
            "ui.state.get",
            "读取交互 UI 当前展示快照（页/区/视图模式/缩放，含 interaction_mode / active_object），不产图像",
            EMPTY_INPUT_SCHEMA,
            read_only=True,
            timeout_seconds=5.0,
            consumes=("UiStateSnapshot",),
            emits=("ViewDescriptor",),
            failure_modes=("invalid_input", "frontend_not_connected"),
            evidence_requirements=("permission_header", "scope"),
            derivation_outputs=("none",),
            invalidation=("ui_state",),
            result_size_policy=state_policy,
        ),
        _spec(
            "ui.selection.resolve",
            "把当前点选 handle（可配 drawing_id 锁定图纸）/ 3D building_object_id 或框选 bbox 解析成命中列表。source=ledger 时带 object_revision_ref 可再调 view.object.card；source=ground_fact（轴线等）无参数卡，直接用 preview（轴线含 label/family/orientation/bbox/spacing/drawing_id）作答。point 仅作共享 handle / 框选消歧，不能单独查询；未命中如实返回空；"
            f"limit 默认 {SELECTION_DEFAULT_LIMIT}，最多 {SELECTION_MAX_LIMIT}，"
            f"超出按 {SELECTION_MAX_LIMIT} 返回，不分页",
            RESOLVE_INPUT_SCHEMA,
            read_only=True,
            timeout_seconds=30.0,
            consumes=("UiStateSnapshot", "CanonicalObjectRevision", "GroundFact"),
            emits=("ViewDescriptor",),
            failure_modes=("invalid_input", "frontend_not_connected"),
            evidence_requirements=("permission_header", "scope"),
            derivation_outputs=("none",),
            invalidation=("ui_state", "ledger"),
            result_size_policy=page_policy(SELECTION_MAX_LIMIT, 65536),
        ),
        _spec(
            "ui.catalog.sheets",
            "列出当前项目切页：drawing_id / 标题 / sheet 编号，供把口语「某页」钉到真实页",
            EMPTY_INPUT_SCHEMA,
            read_only=True,
            timeout_seconds=10.0,
            consumes=("catalog_source",),
            emits=("ViewDescriptor",),
            failure_modes=("unknown_project", "invalid_input"),
            evidence_requirements=("permission_header", "scope", "catalog_source"),
            derivation_outputs=("none",),
            invalidation=("catalog",),
            result_size_policy=catalog_policy,
        ),
        _spec(
            "ui.catalog.regions",
            "列出一页工作集区域",
            REGIONS_INPUT_SCHEMA,
            read_only=True,
            timeout_seconds=10.0,
            consumes=("catalog_source",),
            emits=("ViewDescriptor",),
            failure_modes=("unknown_sheet", "unknown_project", "invalid_input"),
            evidence_requirements=("permission_header", "scope", "catalog_source"),
            derivation_outputs=("none",),
            invalidation=("catalog",),
            result_size_policy=catalog_policy,
        ),
        _spec(
            "ui.show_plan_check",
            "把一次方案对照图纸的核对结果推到方案页核对区，不算账",
            SHOW_PLAN_CHECK_INPUT_SCHEMA,
            read_only=False,
            timeout_seconds=10.0,
            consumes=("GroundFact",),
            emits=("DisplayCommand",),
            failure_modes=(
                "invalid_input", "not_found", "precondition_missing", "frontend_not_connected",
            ),
            evidence_requirements=("permission_header", "scope"),
            derivation_outputs=("none",),
            invalidation=("ui_state", "ground"),
            result_size_policy=ResultSizePolicy(
                max_items=20, max_bytes=16384, overflow="truncate_with_warning",
            ),
        ),
        _spec(
            "ui.reveal_findings",
            "把已记录的问题在对应图纸上标出来（切到该图、按严重度画框、缩放到问题位置）。"
            "只改界面，不改数据；finding_ids≤20 条，与 drawing_id 至少给一个",
            REVEAL_FINDINGS_INPUT_SCHEMA,
            read_only=False,
            timeout_seconds=10.0,
            consumes=("ReviewFinding",),
            emits=("DisplayCommand",),
            failure_modes=(
                "invalid_input", "not_found", "precondition_missing", "frontend_not_connected",
            ),
            evidence_requirements=("permission_header", "scope"),
            derivation_outputs=("none",),
            invalidation=("ui_state", "review_findings"),
            result_size_policy=ResultSizePolicy(
                max_items=20, max_bytes=16384, overflow="truncate_with_warning",
            ),
            output_schema=envelope_output_schema(REVEAL_DATA_PROPERTIES),
        ),
        _spec(
            "ui.show_sheet",
            "向已连接的交互 UI 发送切页 / 切区 / 切 2D·3D 的展示意图，不回像素。可省略 drawing_id，此时用 snapshot 当前/上次 2D 图纸；无快照或空 drawing_id 则 blocked，不要猜页。view_mode=3d 为历史兼容，新对话切 3D 用 ui.show_scene",
            SHOW_SHEET_INPUT_SCHEMA,
            read_only=False,
            timeout_seconds=5.0,
            consumes=("catalog_source",),
            emits=("DisplayCommand",),
            failure_modes=(
                "frontend_not_connected", "unknown_sheet", "unknown_region",
                "unsupported_view_mode", "scope_project_mismatch", "invalid_input",
            ),
            evidence_requirements=("permission_header", "scope", "catalog_source"),
            derivation_outputs=("none",),
            invalidation=("ui_state",),
            result_size_policy=default_policy,
        ),
        _spec(
            "ui.show_scene",
            "切 3D 场景。新对话切 3D 走这里，不要用 ui.show_sheet(view_mode=3d)",
            SHOW_SCENE_INPUT_SCHEMA,
            read_only=False,
            timeout_seconds=5.0,
            consumes=("catalog_source",),
            emits=("DisplayCommand",),
            failure_modes=(
                "frontend_not_connected", "scope_shard_missing",
                "scope_project_mismatch", "invalid_input",
            ),
            evidence_requirements=("permission_header", "scope"),
            derivation_outputs=("none",),
            invalidation=("ui_state",),
            result_size_policy=default_policy,
        ),
        _spec(
            "ui.rotate_view",
            "旋转当前 2D 图纸到 0/90/180/270",
            ROTATE_VIEW_INPUT_SCHEMA,
            read_only=False,
            timeout_seconds=5.0,
            consumes=("UiStateSnapshot",),
            emits=("DisplayCommand",),
            failure_modes=(
                "frontend_not_connected", "scope_project_mismatch", "invalid_input",
            ),
            evidence_requirements=("permission_header", "scope"),
            derivation_outputs=("none",),
            invalidation=("ui_state",),
            result_size_policy=default_policy,
        ),
        _spec(
            "ui.reset_view",
            "复位 2D 视口到适合窗口",
            RESET_VIEW_INPUT_SCHEMA,
            read_only=False,
            timeout_seconds=5.0,
            consumes=("UiStateSnapshot",),
            emits=("DisplayCommand",),
            failure_modes=(
                "frontend_not_connected", "scope_project_mismatch", "invalid_input",
            ),
            evidence_requirements=("permission_header", "scope"),
            derivation_outputs=("none",),
            invalidation=("ui_state",),
            result_size_policy=default_policy,
        ),
        _spec(
            "ui.set_display_mode",
            "切展示器/交互器/主体模型。只切模式不带内容；同时切图纸或场景需配对 ui.show_sheet(view_mode=2d) 或 ui.show_scene",
            SET_DISPLAY_MODE_INPUT_SCHEMA,
            read_only=False,
            timeout_seconds=5.0,
            consumes=("UiStateSnapshot",),
            emits=("DisplayCommand",),
            failure_modes=(
                "frontend_not_connected", "scope_project_mismatch", "invalid_input",
            ),
            evidence_requirements=("permission_header", "scope"),
            derivation_outputs=("none",),
            invalidation=("ui_state",),
            result_size_policy=default_policy,
        ),
        _spec(
            "view.sheet.render",
            "对某页或某工作集请求确定性 2D_Shower，只回 artifact_ref",
            SHEET_RENDER_INPUT_SCHEMA,
            read_only=False,
            timeout_seconds=30.0,
            consumes=("catalog_source",),
            emits=("ArtifactReference",),
            failure_modes=(
                "unknown_sheet", "unknown_region", "renderer_unavailable",
                "sheet_render_failed", "invalid_input",
            ),
            evidence_requirements=("permission_header", "scope", "catalog_source"),
            derivation_outputs=("ArtifactReference",),
            invalidation=("catalog",),
            result_size_policy=default_policy,
        ),
    )


class UiCapabilityFactory:
    """Bind a DisplayPort once and register the display-pilot capabilities."""

    def __init__(
        self,
        display_port: DisplayPort | None = None,
        *,
        view_service: Any = None,
        compiler_outputs_dir: Any = None,
        findings_store: Any = None,
    ) -> None:
        self.display_port: DisplayPort = (
            display_port if display_port is not None else NullDisplayPort()
        )
        self.view_service = view_service
        self.compiler_outputs_dir = compiler_outputs_dir
        self.findings_store = findings_store
        self._specs = {item.capability_id: item for item in ui_capability_specs()}

    def specs(self) -> tuple[CapabilitySpec, ...]:
        return tuple(self._specs[key] for key in UI_CAPABILITY_IDS)

    def executor(self) -> "UiCapabilityExecutor":
        return UiCapabilityExecutor(self)

    def register_into(self, registry: CapabilityRegistry) -> "UiCapabilityExecutor":
        from cdm_ir.capabilities.ui_plan_check import make_show_plan_check_executor
        from cdm_ir.capabilities.ui_reveal_findings import make_reveal_findings_executor

        executor = self.executor()
        direct = {
            "ui.show_plan_check": make_show_plan_check_executor(self.display_port),
            "ui.reveal_findings": make_reveal_findings_executor(
                self.display_port,
                findings_store=self.findings_store,
                compiler_outputs_dir=self.compiler_outputs_dir,
            ),
        }
        for spec in self.specs():
            handler = direct.get(spec.capability_id) or executor.for_capability(
                spec.capability_id
            )
            registry.register(
                spec, handler,
                disposition="llm", enabled=True,
            )
        return executor


class UiCapabilityExecutor:
    def __init__(self, factory: UiCapabilityFactory) -> None:
        self.factory = factory
        self.display_port = factory.display_port
        self._specs = {item.capability_id: item for item in factory.specs()}

    def for_capability(self, capability_id: str):
        if capability_id not in self._specs:
            raise KeyError(f"unknown UI capability: {capability_id}")

        def execute(parameters: Mapping[str, Any], context: Any = None) -> dict[str, Any]:
            return self.execute(capability_id, parameters, context)

        return execute

    def execute(
        self,
        capability_id: str,
        parameters: Mapping[str, Any],
        context: Any = None,
    ) -> dict[str, Any]:
        spec = self._specs.get(capability_id)
        if spec is None:
            return self._result(
                capability_id or "ui.state.get",
                "blocked",
                "invalid_input",
                warnings=("unknown UI capability",),
            )
        try:
            payload = dict(parameters)
            Draft202012Validator(spec.input_schema).validate(payload)
            handler = getattr(self, "_" + capability_id.replace(".", "_"))
            result = handler(payload, context)
            self._assert_safe(result)
            Draft202012Validator(UI_TOOL_OUTPUT_SCHEMA).validate(result)
            return result
        except ValidationError as error:
            return self._result(
                capability_id, "blocked", "invalid_input",
                session_ref=_session_ref(context),
                warnings=(f"invalid_input: {error.message}",),
            )
        except Exception as error:
            return self._result(
                capability_id, "blocked", "invalid_input",
                session_ref=_session_ref(context),
                warnings=(f"{type(error).__name__}: {error}",),
            )

    def _ui_state_get(
        self, parameters: Mapping[str, Any], context: Any
    ) -> dict[str, Any]:
        del parameters
        project_id, error = self._project_id(context, "ui.state.get")
        session_ref = _session_ref(context)
        if error is not None:
            return error
        snapshot = self.display_port.get_state(project_id)
        if snapshot is None:
            return self._result(
                "ui.state.get", "unavailable", "frontend_not_connected",
                session_ref=session_ref,
                warnings=("ui state has not been reported",),
            )
        safe = self._safe_mapping(snapshot)
        return self._result(
            "ui.state.get", "ok", None,
            session_ref=session_ref,
            snapshot=safe,
        )

    def _ui_selection_resolve(
        self, parameters: Mapping[str, Any], context: Any
    ) -> dict[str, Any]:
        from cdm_ir.vnext.selection_resolve import (
            MISS_NO_SELECTION,
            cad_entity_id,
            load_compiler_objects,
            query_from_snapshot,
            resolve_selection,
        )

        requested_limit = int(parameters.get("limit") or SELECTION_DEFAULT_LIMIT)
        limit = min(requested_limit, SELECTION_MAX_LIMIT)
        project_id, error = self._project_id(context, "ui.selection.resolve")
        session_ref = _session_ref(context)
        if error is not None:
            return error
        mismatch = self._project_mismatch(project_id, session_ref, "ui.selection.resolve")
        if mismatch is not None:
            return mismatch
        snapshot = self.display_port.get_state(project_id)
        project_ref = ""
        scope = getattr(context, "scope", None)
        if scope is not None:
            project_ref = str(getattr(scope, "project_ref", "") or "")
        # Same shape the dev API accepts (dev_api._resolve_for_project): an
        # explicit drawing_id scopes the handle via the cad-entity object_id,
        # and rides along on a bbox that names no sheet of its own.
        handle = str(parameters.get("handle") or "")
        drawing_id = str(parameters.get("drawing_id") or "").strip()
        object_id = str(parameters.get("object_id") or "")
        if handle and drawing_id and not object_id:
            object_id = cad_entity_id(drawing_id, handle)
        bbox = parameters.get("bbox")
        if isinstance(bbox, Mapping) and drawing_id and not bbox.get("drawing_id"):
            bbox = {**bbox, "drawing_id": drawing_id}
        query = query_from_snapshot(
            snapshot if isinstance(snapshot, Mapping) else None,
            handle=handle,
            object_id=object_id,
            bbox=bbox,
            limit=limit,
            project_ref=project_ref,
            building_object_id=str(parameters.get("building_object_id") or ""),
            building_object_ids=parameters.get("building_object_ids"),
            point=parameters.get("point"),
        )
        if query is None:
            return self._result(
                "ui.selection.resolve", "ok", None,
                session_ref=session_ref,
                hits=[],
                miss_reason=MISS_NO_SELECTION,
                truncated=False,
                limit=limit,
                warnings=limit_warnings(requested_limit, SELECTION_MAX_LIMIT, paged=False),
            )
        facts, objects, bindings = self._resolve_sources(project_ref)
        result = resolve_selection(
            query,
            facts=facts,
            objects=objects,
            bindings=bindings,
            compiler_objects=load_compiler_objects(self.factory.compiler_outputs_dir),
        )
        payload = self._result(
            "ui.selection.resolve", "ok", None,
            session_ref=session_ref,
            hits=[item.as_dict() for item in result.hits],
            miss_reason=result.miss_reason or None,
            truncated=result.truncated,
            limit=result.limit,
            warnings=[
                *limit_warnings(
                    requested_limit, SELECTION_MAX_LIMIT, paged=False,
                    more="还有命中未返回，请缩小选择范围后再查。" if result.truncated else "",
                ),
                *((result.warning,) if result.warning else ()),
            ],
        )
        return payload

    def _resolve_sources(
        self, project_ref: str = ""
    ) -> tuple[list[Any], list[Any], list[Any]]:
        from cdm_ir.vnext.selection_resolve import load_resolve_sources

        return load_resolve_sources(
            self.factory.view_service,
            project_ref=project_ref,
        )

    def _ui_catalog_sheets(
        self, parameters: Mapping[str, Any], context: Any
    ) -> dict[str, Any]:
        del parameters
        project_id, error = self._project_id(context, "ui.catalog.sheets")
        session_ref = _session_ref(context)
        if error is not None:
            return error
        mismatch = self._project_mismatch(project_id, session_ref, "ui.catalog.sheets")
        if mismatch is not None:
            return mismatch
        digest = self._digest_payload(project_id)
        if digest is not None and list(digest.get("sheets") or ()):
            sheets = [self._sheet_row(self._sheet_from_digest(item)) for item in digest.get("sheets") or ()]
            return self._result(
                "ui.catalog.sheets", "ok", None,
                session_ref=session_ref, sheets=sheets,
            )
        rows = self.display_port.list_sheet_rows(project_id)
        if rows is None:
            return self._result(
                "ui.catalog.sheets", "unavailable", "unknown_project",
                session_ref=session_ref,
            )
        sheets = [self._sheet_row(item) for item in rows]
        return self._result(
            "ui.catalog.sheets", "ok", None,
            session_ref=session_ref, sheets=sheets,
        )

    def _ui_catalog_regions(
        self, parameters: Mapping[str, Any], context: Any
    ) -> dict[str, Any]:
        project_id, error = self._project_id(context, "ui.catalog.regions")
        session_ref = _session_ref(context)
        if error is not None:
            return error
        mismatch = self._project_mismatch(project_id, session_ref, "ui.catalog.regions")
        if mismatch is not None:
            return mismatch
        drawing_id = str(parameters["drawing_id"])
        if not DRAWING_TOKEN.match(drawing_id):
            return self._result(
                "ui.catalog.regions", "blocked", "invalid_input",
                session_ref=session_ref,
                warnings=("drawing_id is not a closed token",),
            )
        digest = self._digest_payload(project_id)
        if digest is not None:
            digest_sheets = [
                item for item in (digest.get("sheets") or ())
                if isinstance(item, Mapping)
            ]
            if not self._find_sheet(digest_sheets, drawing_id):
                return self._result(
                    "ui.catalog.regions", "blocked", "unknown_sheet",
                    session_ref=session_ref,
                )
            regions = [
                self._region_row(item)
                for item in (digest.get("regions") or ())
                if isinstance(item, Mapping)
                and str(item.get("drawing_id") or "") == drawing_id
            ]
            return self._result(
                "ui.catalog.regions", "ok", None,
                session_ref=session_ref, regions=regions,
            )
        sheets = self.display_port.list_sheet_rows(project_id)
        if sheets is None:
            return self._result(
                "ui.catalog.regions", "unavailable", "unknown_project",
                session_ref=session_ref,
            )
        rows = self.display_port.list_region_rows(project_id, drawing_id)
        if rows is None or not self._find_sheet(sheets, drawing_id):
            return self._result(
                "ui.catalog.regions", "blocked", "unknown_sheet",
                session_ref=session_ref,
            )
        regions = [self._region_row(item) for item in rows]
        return self._result(
            "ui.catalog.regions", "ok", None,
            session_ref=session_ref, regions=regions,
        )

    def _resolve_show_sheet_drawing_id(
        self,
        parameters: Mapping[str, Any],
        project_id: str,
        session_ref: str | None,
    ) -> tuple[str | None, dict[str, Any] | None]:
        raw = parameters.get("drawing_id")
        if raw is None or str(raw).strip() == "":
            snapshot = self.display_port.get_state(project_id)
            drawing_id = ""
            if isinstance(snapshot, Mapping):
                drawing_id = str(snapshot.get("drawing_id") or "").strip()
            if not drawing_id:
                return None, self._result(
                    "ui.show_sheet", "blocked", "invalid_input",
                    session_ref=session_ref,
                    warnings=(
                        "drawing_id omitted and snapshot has no current 2D sheet; "
                        "pass drawing_id or open a 2D sheet first",
                    ),
                )
        else:
            drawing_id = str(raw)
        if not DRAWING_TOKEN.match(drawing_id):
            return None, self._result(
                "ui.show_sheet", "blocked", "invalid_input",
                session_ref=session_ref,
                warnings=("drawing_id is not a closed token",),
            )
        return drawing_id, None

    def _ui_show_sheet(
        self, parameters: Mapping[str, Any], context: Any
    ) -> dict[str, Any]:
        project_id, error = self._project_id(context, "ui.show_sheet")
        session_ref = _session_ref(context)
        if error is not None:
            return error
        mismatch = self._project_mismatch(project_id, session_ref, "ui.show_sheet")
        if mismatch is not None:
            return mismatch
        view_mode = str(parameters["view_mode"])
        if view_mode not in {"2d", "3d"}:
            return self._result(
                "ui.show_sheet", "blocked", "unsupported_view_mode",
                session_ref=session_ref,
            )
        drawing_id, drawing_error = self._resolve_show_sheet_drawing_id(
            parameters, project_id, session_ref,
        )
        if drawing_error is not None or not drawing_id:
            return drawing_error or self._result(
                "ui.show_sheet", "blocked", "invalid_input",
                session_ref=session_ref,
                warnings=(
                    "drawing_id omitted and snapshot has no current 2D sheet; "
                    "pass drawing_id or open a 2D sheet first",
                ),
            )
        region_id = _optional_token(parameters.get("region_id"))
        if region_id == "":
            return self._result(
                "ui.show_sheet", "blocked", "invalid_input",
                session_ref=session_ref,
                warnings=("region_id is not a closed token",),
            )
        sheets = self.display_port.list_sheet_rows(project_id)
        if view_mode == "2d":
            if sheets is None:
                if self.display_port.subscriber_count(project_id) == 0:
                    return self._result(
                        "ui.show_sheet", "blocked", "frontend_not_connected",
                        session_ref=session_ref,
                    )
                return self._result(
                    "ui.show_sheet", "unavailable", "unknown_project",
                    session_ref=session_ref,
                )
            sheet = self._find_sheet(sheets, drawing_id)
            if sheet is None:
                return self._result(
                    "ui.show_sheet", "blocked", "unknown_sheet",
                    session_ref=session_ref,
                )
            resolved = self._resolve_kind(parameters, sheet, region_id)
            if resolved[0] == "blocked":
                return self._result(
                    "ui.show_sheet", "blocked", resolved[1],
                    session_ref=session_ref,
                )
            render_kind, region_id = resolved
            if render_kind == "working_set":
                regions = self.display_port.list_region_rows(project_id, drawing_id)
                if regions is None or not any(
                    str(item.get("region_id") or "") == region_id for item in regions
                ):
                    return self._result(
                        "ui.show_sheet", "blocked", "unknown_region",
                        session_ref=session_ref,
                    )
            title = str(sheet.get("title") or drawing_id)
        else:
            render_kind = str(parameters.get("render_kind") or "sheet")
            if render_kind not in {"working_set", "sheet"}:
                render_kind = "sheet"
            title = drawing_id
            if sheets is not None:
                sheet = self._find_sheet(sheets, drawing_id)
                if sheet is not None:
                    title = str(sheet.get("title") or drawing_id)
        if self.display_port.subscriber_count(project_id) == 0:
            return self._result(
                "ui.show_sheet", "blocked", "frontend_not_connected",
                session_ref=session_ref,
            )
        request_id, turn_id, call_id = _request_ids(context, session_ref)
        fit = True if "fit" not in parameters else bool(parameters["fit"])
        command = {
            "action": "show_sheet",
            "request_id": request_id,
            "session_ref": session_ref,
            "turn_id": turn_id,
            "call_id": call_id,
            "project_id": project_id,
            "drawing_id": drawing_id,
            "region_id": region_id,
            "view_mode": view_mode,
            "render_kind": render_kind,
            "artifact_ref": _sheet_artifact_ref(
                project_id, drawing_id, render_kind, region_id,
            ),
            "fit": fit,
            "resolved_title": title,
        }
        self.display_port.enqueue_show(command)
        opened = [f"drawing:{drawing_id}"]
        if region_id:
            opened.append(f"region:{drawing_id}/{region_id}")
        return self._result(
            "ui.show_sheet", "accepted", None,
            session_ref=session_ref, request_id=request_id,
            opened_refs=tuple(opened), command=command,
        )

    def _ui_show_scene(
        self, parameters: Mapping[str, Any], context: Any
    ) -> dict[str, Any]:
        from cdm_ir.vnext.desktop_bridge.scene import (
            RENDER3D_PREFIX,
            parse_render3d_ref,
            scene_label,
            scene_scope_ok,
        )

        project_id, error = self._project_id(context, "ui.show_scene")
        session_ref = _session_ref(context)
        if error is not None:
            return error
        mismatch = self._project_mismatch(project_id, session_ref, "ui.show_scene")
        if mismatch is not None:
            return mismatch
        scene_scope = str(parameters["scene_scope"])
        if not scene_scope_ok(scene_scope):
            return self._result(
                "ui.show_scene", "blocked", "invalid_input",
                session_ref=session_ref,
                warnings=("scene_scope is not a closed token",),
            )
        artifact_ref = parameters.get("artifact_ref")
        artifact_text = str(artifact_ref).strip() if artifact_ref is not None else ""
        if artifact_text:
            if parse_render3d_ref(artifact_text) is None or not artifact_text.startswith(RENDER3D_PREFIX):
                return self._result(
                    "ui.show_scene", "blocked", "invalid_input",
                    session_ref=session_ref,
                    warnings=("artifact_ref must be artifact:render3d:shower-3d@1.0.0:…",),
                )
        if self.display_port.subscriber_count(project_id) == 0:
            return self._result(
                "ui.show_scene", "blocked", "frontend_not_connected",
                session_ref=session_ref,
            )
        resolver = getattr(self.display_port, "resolve_scene", None)
        resolved_ref = artifact_text or None
        if callable(resolver):
            resolved = dict(resolver(project_id, scene_scope, artifact_text or None) or {})
            status = str(resolved.get("status") or "")
            if status != "ok":
                reason = str(resolved.get("reason_code") or "scope_shard_missing")
                if reason not in REASON_CODES:
                    reason = "scope_shard_missing"
                mapped = "blocked" if reason == "invalid_input" else "unavailable"
                return self._result(
                    "ui.show_scene", mapped, reason,
                    session_ref=session_ref,
                )
            if resolved.get("artifact_ref"):
                resolved_ref = str(resolved["artifact_ref"])
        elif not resolved_ref:
            return self._result(
                "ui.show_scene", "unavailable", "scope_shard_missing",
                session_ref=session_ref,
            )
        request_id, turn_id, call_id = _request_ids(context, session_ref)
        fit = True if "fit" not in parameters else bool(parameters["fit"])
        title = scene_label(scene_scope)
        command = {
            "action": "show_scene",
            "request_id": request_id,
            "session_ref": session_ref,
            "turn_id": turn_id,
            "call_id": call_id,
            "project_id": project_id,
            "scene_scope": scene_scope,
            "artifact_ref": resolved_ref,
            "fit": fit,
            "view_mode": "3d",
            "resolved_title": title,
        }
        self.display_port.enqueue_show(command)
        opened = [f"scene:{scene_scope}"]
        if resolved_ref:
            opened.append(resolved_ref)
        return self._result(
            "ui.show_scene", "accepted", None,
            session_ref=session_ref, request_id=request_id,
            opened_refs=tuple(opened), command=command,
            artifact_ref=resolved_ref,
        )

    def _ui_rotate_view(
        self, parameters: Mapping[str, Any], context: Any
    ) -> dict[str, Any]:
        project_id, error = self._project_id(context, "ui.rotate_view")
        session_ref = _session_ref(context)
        if error is not None:
            return error
        mismatch = self._project_mismatch(project_id, session_ref, "ui.rotate_view")
        if mismatch is not None:
            return mismatch
        if self.display_port.subscriber_count(project_id) == 0:
            return self._result(
                "ui.rotate_view", "blocked", "frontend_not_connected",
                session_ref=session_ref,
            )
        current = 0
        snapshot = self.display_port.get_state(project_id) or {}
        raw_current = snapshot.get("rotation", 0)
        if raw_current in ROTATE_ANGLES:
            current = int(raw_current)
        if "angle" in parameters:
            angle = int(parameters["angle"])
        else:
            angle = (current + 90) % 360
        request_id, turn_id, call_id = _request_ids(context, session_ref)
        command = {
            "action": "rotate_view",
            "request_id": request_id,
            "session_ref": session_ref,
            "turn_id": turn_id,
            "call_id": call_id,
            "project_id": project_id,
            "angle": angle,
        }
        if "delta" in parameters:
            command["delta"] = 90
        self.display_port.enqueue_show(command)
        return self._result(
            "ui.rotate_view", "accepted", None,
            session_ref=session_ref, request_id=request_id,
            command=command,
        )

    def _ui_reset_view(
        self, parameters: Mapping[str, Any], context: Any
    ) -> dict[str, Any]:
        del parameters
        project_id, error = self._project_id(context, "ui.reset_view")
        session_ref = _session_ref(context)
        if error is not None:
            return error
        mismatch = self._project_mismatch(project_id, session_ref, "ui.reset_view")
        if mismatch is not None:
            return mismatch
        if self.display_port.subscriber_count(project_id) == 0:
            return self._result(
                "ui.reset_view", "blocked", "frontend_not_connected",
                session_ref=session_ref,
            )
        request_id, turn_id, call_id = _request_ids(context, session_ref)
        command = {
            "action": "reset_view",
            "request_id": request_id,
            "session_ref": session_ref,
            "turn_id": turn_id,
            "call_id": call_id,
            "project_id": project_id,
            "fit": True,
        }
        self.display_port.enqueue_show(command)
        return self._result(
            "ui.reset_view", "accepted", None,
            session_ref=session_ref, request_id=request_id,
            command=command,
        )

    def _ui_set_display_mode(
        self, parameters: Mapping[str, Any], context: Any
    ) -> dict[str, Any]:
        project_id, error = self._project_id(context, "ui.set_display_mode")
        session_ref = _session_ref(context)
        if error is not None:
            return error
        mismatch = self._project_mismatch(project_id, session_ref, "ui.set_display_mode")
        if mismatch is not None:
            return mismatch
        if self.display_port.subscriber_count(project_id) == 0:
            return self._result(
                "ui.set_display_mode", "blocked", "frontend_not_connected",
                session_ref=session_ref,
            )
        mode = str(parameters.get("mode") or "")
        if mode not in DISPLAY_MODES:
            return self._result(
                "ui.set_display_mode", "blocked", "invalid_input",
                session_ref=session_ref,
                warnings=("mode must be shower, interactor, or building",),
            )
        request_id, turn_id, call_id = _request_ids(context, session_ref)
        command = {
            "action": "set_display_mode",
            "request_id": request_id,
            "session_ref": session_ref,
            "turn_id": turn_id,
            "call_id": call_id,
            "project_id": project_id,
            "mode": mode,
        }
        self.display_port.enqueue_show(command)
        return self._result(
            "ui.set_display_mode", "accepted", None,
            session_ref=session_ref, request_id=request_id,
            command=command,
        )

    def _view_sheet_render(
        self, parameters: Mapping[str, Any], context: Any
    ) -> dict[str, Any]:
        project_id, error = self._project_id(context, "view.sheet.render")
        session_ref = _session_ref(context)
        if error is not None:
            return error
        mismatch = self._project_mismatch(project_id, session_ref, "view.sheet.render")
        if mismatch is not None:
            return mismatch
        drawing_id = str(parameters["drawing_id"])
        if not DRAWING_TOKEN.match(drawing_id):
            return self._result(
                "view.sheet.render", "blocked", "invalid_input",
                session_ref=session_ref,
                warnings=("drawing_id is not a closed token",),
            )
        region_id = _optional_token(parameters.get("region_id"))
        if region_id == "":
            return self._result(
                "view.sheet.render", "blocked", "invalid_input",
                session_ref=session_ref,
                warnings=("region_id is not a closed token",),
            )
        sheets = self.display_port.list_sheet_rows(project_id)
        if sheets is None:
            return self._result(
                "view.sheet.render", "unavailable", "unknown_project",
                session_ref=session_ref,
            )
        sheet = self._find_sheet(sheets, drawing_id)
        if sheet is None:
            return self._result(
                "view.sheet.render", "blocked", "unknown_sheet",
                session_ref=session_ref,
            )
        resolved = self._resolve_kind(parameters, sheet, region_id)
        if resolved[0] == "blocked":
            return self._result(
                "view.sheet.render", "blocked", resolved[1],
                session_ref=session_ref,
            )
        render_kind, region_id = resolved
        if render_kind == "working_set":
            regions = self.display_port.list_region_rows(project_id, drawing_id)
            if regions is None or not any(
                str(item.get("region_id") or "") == region_id for item in regions
            ):
                return self._result(
                    "view.sheet.render", "blocked", "unknown_region",
                    session_ref=session_ref,
                )
        raw = dict(self.display_port.render_sheet(
            project_id, drawing_id, region_id=region_id, render_kind=render_kind,
        ) or {})
        status = str(raw.get("status") or "unavailable")
        reason = raw.get("reason_code")
        warnings = tuple(
            str(item) for item in (raw.get("warnings") or ()) if str(item).strip()
        )
        artifact_ref = raw.get("artifact_ref")
        if status == "ok":
            if not isinstance(artifact_ref, str) or not artifact_ref.startswith("artifact:"):
                constructed = _sheet_artifact_ref(
                    project_id, drawing_id, render_kind, region_id,
                )
                artifact_ref = constructed
            return self._result(
                "view.sheet.render", "ok", None,
                session_ref=session_ref, artifact_ref=artifact_ref,
                warnings=warnings,
            )
        if status not in STATUS_VALUES:
            status = "unavailable"
        if reason not in REASON_CODES:
            reason = "sheet_render_failed" if status == "blocked" else "renderer_unavailable"
        return self._result(
            "view.sheet.render", status, reason,
            session_ref=session_ref, warnings=warnings,
        )

    def _project_id(
        self, context: Any, capability_id: str
    ) -> tuple[str, dict[str, Any] | None]:
        scope = getattr(context, "scope", None)
        raw = ""
        if scope is not None:
            raw = str(getattr(scope, "project_ref", "") or "")
        if not raw:
            action = getattr(context, "action", None)
            action_scope = getattr(action, "scope", None)
            raw = str(getattr(action_scope, "project_ref", "") or "")
        project_id = raw[8:] if raw.startswith("project:") else raw
        project_id = project_id.strip()
        if not project_id:
            return "", self._result(
                capability_id, "blocked", "invalid_input",
                session_ref=_session_ref(context),
                warnings=("project_id is missing from scope",),
            )
        return project_id, None

    def _project_mismatch(
        self, project_id: str, session_ref: str | None, capability_id: str
    ) -> dict[str, Any] | None:
        bound = getattr(self.display_port, "project_id", None)
        if bound and str(bound) != project_id:
            return self._result(
                capability_id, "blocked", "scope_project_mismatch",
                session_ref=session_ref,
            )
        return None

    @staticmethod
    def _find_sheet(
        rows: Sequence[Mapping[str, Any]], drawing_id: str
    ) -> Mapping[str, Any] | None:
        for item in rows:
            if str(item.get("drawing_id") or "") == drawing_id:
                return item
        return None

    @staticmethod
    def _resolve_kind(
        parameters: Mapping[str, Any],
        sheet: Mapping[str, Any],
        region_id: str | None,
    ) -> tuple[str, str | None] | tuple[str, str]:
        if "render_kind" in parameters:
            render_kind = str(parameters["render_kind"])
        elif region_id:
            render_kind = "working_set"
        else:
            render_kind = str(sheet.get("default_kind") or "")
        if render_kind == "unavailable" or render_kind not in {"working_set", "sheet"}:
            return ("blocked", "unknown_sheet")
        if render_kind == "working_set" and not region_id:
            region_id = str(sheet.get("default_region_id") or "") or None
        if render_kind == "working_set" and not region_id:
            return ("blocked", "unknown_region")
        return render_kind, region_id

    @staticmethod
    def _sheet_row(item: Mapping[str, Any]) -> dict[str, Any]:
        raw = dict(item)
        if "sheet_id" not in raw and raw.get("sheet_ref"):
            raw["sheet_id"] = raw.get("sheet_ref")
        row = {
            "drawing_id": str(raw.get("drawing_id") or ""),
            "title": str(raw.get("title") or raw.get("drawing_id") or ""),
            "entity_count": int(raw.get("entity_count") or 0),
            "default_kind": str(raw.get("default_kind") or "unavailable"),
            "default_region_id": raw.get("default_region_id"),
            "has_sheet_png": bool(raw.get("has_sheet_png")),
            "working_set_count": int(raw.get("working_set_count") or 0),
        }
        sheet_id = raw.get("sheet_id")
        if sheet_id:
            row["sheet_id"] = str(sheet_id)
        if row["default_region_id"] is not None:
            row["default_region_id"] = str(row["default_region_id"])
        if raw.get("discipline"):
            row["discipline"] = str(raw.get("discipline"))
        return row

    @staticmethod
    def _sheet_from_digest(item: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "drawing_id": str(item.get("drawing_id") or ""),
            "title": str(item.get("title") or item.get("drawing_id") or ""),
            "entity_count": int(item.get("entity_count") or 0),
            "default_kind": str(item.get("default_kind") or "unavailable"),
            "default_region_id": item.get("default_region_id"),
            "has_sheet_png": bool(item.get("has_sheet_png")),
            "working_set_count": int(item.get("working_set_count") or item.get("region_count") or 0),
            "discipline": item.get("discipline"),
        }

    def _digest_payload(self, project_id: str) -> Mapping[str, Any] | None:
        getter = getattr(self.display_port, "get_digest", None)
        if not callable(getter):
            return None
        raw = getter(project_id)
        return raw if isinstance(raw, Mapping) else None

    @staticmethod
    def _region_row(item: Mapping[str, Any]) -> dict[str, Any]:
        row = {
            "region_id": str(item.get("region_id") or ""),
            "label": str(item.get("label") or item.get("region_id") or ""),
            "in_count": int(item.get("in_count") or 0),
        }
        box = item.get("bbox")
        if isinstance(box, (list, tuple)) and len(box) == 4:
            try:
                row["bbox"] = [float(part) for part in box]
            except (TypeError, ValueError):
                pass
        if item.get("unit"):
            row["unit"] = str(item.get("unit"))
        return row

    def _safe_mapping(self, value: Mapping[str, Any]) -> dict[str, Any] | None:
        payload = dict(value)
        try:
            self._assert_safe(payload)
        except ValueError:
            return None
        return payload

    @classmethod
    def _assert_safe(cls, value: Any, trail: tuple[str, ...] = ()) -> None:
        forbidden = {
            "bytes", "binary", "base64", "image", "image_bytes", "glb_content",
            "mesh_content", "file_path", "path", "callable", "shell", "png_url",
        }
        if isinstance(value, Mapping):
            for key, child in value.items():
                normalized = str(key).casefold()
                if normalized in forbidden or normalized.endswith(("_bytes", "_path")):
                    raise ValueError(
                        f"forbidden UI payload field: {'.'.join((*trail, str(key)))}"
                    )
                if normalized in SCOPE_ARG_KEYS and normalized != "discipline":
                    raise ValueError(
                        f"forbidden UI payload field: {'.'.join((*trail, str(key)))}"
                    )
                cls._assert_safe(child, (*trail, str(key)))
        elif isinstance(value, (list, tuple)):
            for index, child in enumerate(value):
                cls._assert_safe(child, (*trail, str(index)))
        elif isinstance(value, (bytes, bytearray, memoryview)):
            raise ValueError("binary UI payloads are forbidden")
        elif isinstance(value, str) and value.strip().casefold().startswith("data:"):
            raise ValueError("inline media UI payloads are forbidden")

    @staticmethod
    def _result(
        capability_id: str,
        status: str,
        reason_code: str | None,
        *,
        session_ref: str | None = None,
        request_id: str | None = None,
        opened_refs: tuple[str, ...] = (),
        warnings: tuple[str, ...] | list[str] = (),
        snapshot: Mapping[str, Any] | None = None,
        sheets: list[dict[str, Any]] | None = None,
        regions: list[dict[str, Any]] | None = None,
        command: Mapping[str, Any] | None = None,
        artifact_ref: str | None = None,
        hits: list[dict[str, Any]] | None = None,
        miss_reason: str | None = None,
        truncated: bool | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        payload = {
            "capability_id": capability_id,
            "status": status,
            "reason_code": reason_code,
            "warnings": list(warnings),
            "session_ref": session_ref,
            "request_id": request_id,
            "opened_refs": list(dict.fromkeys(opened_refs)),
        }
        if snapshot is not None:
            payload["snapshot"] = dict(snapshot)
        if sheets:
            payload["sheets"] = list(sheets)
        if regions:
            payload["regions"] = list(regions)
        if command is not None:
            payload["command"] = dict(command)
        if artifact_ref:
            payload["artifact_ref"] = artifact_ref
        if hits is not None:
            payload["hits"] = list(hits)
        if miss_reason:
            payload["miss_reason"] = miss_reason
        if truncated is not None:
            payload["truncated"] = truncated
        if limit is not None:
            payload["limit"] = limit
        return payload


def _session_ref(context: Any) -> str | None:
    if context is None:
        return None
    value = getattr(context, "session_ref", None)
    text = str(value).strip() if value else ""
    return text or None


def _request_ids(context: Any, session_ref: str | None) -> tuple[str, str, str]:
    call_id = "call-1"
    turn_id = "turn-1"
    if context is not None:
        request = getattr(context, "request", None)
        action = getattr(context, "action", None)
        raw_call = getattr(request, "action_id", None) or getattr(action, "action_id", None)
        if raw_call:
            call_id = str(raw_call)
        raw_turn = getattr(context, "turn_id", None)
        if raw_turn:
            turn_id = str(raw_turn)
    session = session_ref or stable_id("session", call_id)
    return f"display:{session}:{turn_id}:{call_id}", turn_id, call_id


def _optional_token(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if not DRAWING_TOKEN.match(text):
        return ""
    return text


def _sheet_artifact_ref(
    project_id: str, drawing_id: str, render_kind: str, region_id: str | None
) -> str:
    region = region_id or "sheet"
    return (
        f"artifact:sheet-render:shower-2d@1.0.0:"
        f"{project_id}:{drawing_id}:{render_kind}:{region}:96"
    )


__all__ = [
    "DisplayPort",
    "NullDisplayPort",
    "RESET_VIEW_INPUT_SCHEMA",
    "ROTATE_VIEW_INPUT_SCHEMA",
    "SET_DISPLAY_MODE_INPUT_SCHEMA",
    "SHOW_SCENE_INPUT_SCHEMA",
    "SHOW_SHEET_INPUT_SCHEMA",
    "UI_CAPABILITY_IDS",
    "UI_TOOL_OUTPUT_SCHEMA",
    "UiCapabilityExecutor",
    "UiCapabilityFactory",
    "ui_capability_specs",
]
