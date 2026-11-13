"""Display hub: UI state registry, SSE command bus, and WP-1 DisplayPort."""

from __future__ import annotations

import json
import queue
import re
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from collections.abc import Sequence
from typing import Any, Mapping, Protocol, runtime_checkable

from .catalog import check_token, get_sheet, list_regions, list_sheets, project_root
from .errors import BridgeError
from .render import DEFAULT_DPI, render_drawing

UI_STATE_SCHEMA_VERSION = "1.1.0"
UI_STATE_SCHEMA_VERSIONS = frozenset({"1.0.0", "1.1.0", "1.2.0", "1.3.0"})
HEARTBEAT_SECONDS = 15
VIEW_MODES = frozenset({"2d", "3d"})
RENDER_KINDS = frozenset({"working_set", "sheet", "unavailable"})
INTERACTION_MODES = frozenset({"shower", "interactor"})
INTERACTION_TOOLS = frozenset({"pick", "box"})
OBJECT_NAMESPACES = frozenset({"cad_entity", "scene_object"})
OBJECT_KINDS = frozenset({"stroke", "fill", "text", "dimension", "solid"})
SELECTION_RENDER_KINDS = frozenset({"working_set", "sheet"})
COMMAND_STATUSES = frozenset({"accepted", "applied", "failed", "blocked"})
ACK_STATUSES = frozenset({"applied", "failed"})
SHOW_ACTION = "show_sheet"
SHOW_SCENE_ACTION = "show_scene"
SHOW_PLAN_CHECK_ACTION = "show_plan_check"
REVEAL_FINDINGS_ACTION = "reveal_findings"
ROTATE_ACTION = "rotate_view"
RESET_ACTION = "reset_view"
SET_DISPLAY_MODE_ACTION = "set_display_mode"
SHOW_ACTIONS = frozenset({SHOW_ACTION, SHOW_SCENE_ACTION})
DISPLAY_ACTIONS = frozenset({
    SHOW_ACTION, SHOW_SCENE_ACTION, SHOW_PLAN_CHECK_ACTION, REVEAL_FINDINGS_ACTION,
    ROTATE_ACTION, RESET_ACTION, SET_DISPLAY_MODE_ACTION,
})
ROTATIONS = frozenset({0, 90, 180, 270})
DISPLAY_MODES = frozenset({"shower", "interactor", "building"})
SHOW_RENDER_KINDS = frozenset({"working_set", "sheet"})
SNAPSHOT_KEYS = frozenset({
    "schema_version",
    "client_id",
    "session_ref",
    "project_id",
    "connected",
    "view_mode",
    "drawing_id",
    "region_id",
    "render_kind",
    "sheet_title",
    "viewport",
    "readiness_3d",
    "last_command",
    "interaction_mode",
    "interaction_tool",
    "active_object",
    "selection_region",
    "rotation",
    "display_mode",
    "plan_check",
    "finding_overlay",
    "updated_at",
})
CARRY_FORWARD_KEYS = ("plan_check", "finding_overlay")
FINDING_OVERLAY_KEYS = frozenset({
    "drawing_id",
    "visible",
    "shown_finding_ids",
    "active_finding_id",
    "revealed_request_id",
})
FINDING_OVERLAY_MAX_IDS = 50
FINDING_ID_MAX = 128
PLAN_CHECK_KEYS = frozenset({
    "plan_filename",
    "inbox_entry_id",
    "finding_count",
    "p0_count",
    "active_finding_id",
})
PLAN_CHECK_REQUIRED = (
    "plan_filename",
    "inbox_entry_id",
    "finding_count",
    "p0_count",
    "active_finding_id",
)
SNAPSHOT_REQUIRED = (
    "schema_version",
    "client_id",
    "project_id",
    "connected",
    "view_mode",
    "drawing_id",
    "updated_at",
)
VIEWPORT_REQUIRED = ("zoom", "pan_x", "pan_y")
READINESS_REQUIRED = ("ready", "interactive", "reason_codes")
LAST_COMMAND_REQUIRED = ("request_id", "status")
ACTIVE_OBJECT_REQUIRED = ("object_id", "object_namespace", "drawing_id")
ACTIVE_OBJECT_KEYS = frozenset({
    "object_id",
    "object_namespace",
    "drawing_id",
    "region_id",
    "handle",
    "instance_id",
    "dxf",
    "kind",
    "bbox",
    "point",
    "label",
    "fact_ref",
    "scene_object_id",
    "solid_id",
    "building_object_ids",
})
SELECTION_REGION_REQUIRED = ("xmin", "ymin", "xmax", "ymax", "frame")
SELECTION_REGION_KEYS = frozenset({
    "xmin", "ymin", "xmax", "ymax", "frame", "drawing_id", "region_id", "render_kind",
})
CAD_ENTITY_OBJECT_ID = re.compile(r"^cad-entity:([^:]+):([^:]+)$")
CLIENT_ID_MAX = 64
OBJECT_ID_MAX = 256
LABEL_MAX = 200
SCENE_OBJECT_ID_MAX = 256
SOLID_ID_MAX = 256
BUILDING_OBJECT_IDS_MAX = 64
ZOOM_MIN = 0.05
ZOOM_MAX = 20
ARTIFACT_PRODUCER = "shower-2d@1.0.0"


@runtime_checkable
class DisplayPort(Protocol):
    """Same surface as ``cdm_ir.capabilities.ui_tools.DisplayPort``.

    Injected by tool invoke via ``runtime.capability_registry(display_port=hub.port())``.
    """

    def get_state(self, project_id: str) -> Mapping[str, Any] | None:
        """Latest UiStateSnapshot, or None if never reported."""

    def list_sheet_rows(self, project_id: str) -> Sequence[Mapping[str, Any]] | None:
        """Compiler sheet rows, or None when the project is unknown."""

    def list_region_rows(
        self, project_id: str, drawing_id: str
    ) -> Sequence[Mapping[str, Any]] | None:
        """Working-set rows, or None when the sheet is unknown."""

    def render_sheet(
        self,
        project_id: str,
        drawing_id: str,
        *,
        region_id: str | None,
        render_kind: str,
    ) -> Mapping[str, Any]:
        """Path-B raster. Return artifact_ref / status; never png_url."""

    def enqueue_show(self, command: Mapping[str, Any]) -> Mapping[str, Any]:
        """Push an authorized display_command onto the SSE bus."""

    def subscriber_count(self, project_id: str) -> int:
        """Connected EventSource count. 0 ⇒ ui.show_sheet is blocked."""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _parse_ts(value: str) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _nullable_str(value: Any, *, field: str, max_length: int | None = None) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise BridgeError("bad_request", f"{field} must be a string or null")
    if max_length is not None and len(value) > max_length:
        raise BridgeError("bad_request", f"{field} exceeds {max_length} characters")
    return value


def _require_str(value: Any, *, field: str, min_length: int = 1, max_length: int | None = None) -> str:
    if not isinstance(value, str):
        raise BridgeError("bad_request", f"{field} must be a string")
    if len(value) < min_length:
        raise BridgeError("bad_request", f"{field} is required")
    if max_length is not None and len(value) > max_length:
        raise BridgeError("bad_request", f"{field} exceeds {max_length} characters")
    return value


def validate_ui_state(body: Mapping[str, Any]) -> dict[str, Any]:
    extra = set(body) - SNAPSHOT_KEYS
    if extra:
        raise BridgeError("bad_request", f"unknown fields: {sorted(extra)}")
    missing = [key for key in SNAPSHOT_REQUIRED if key not in body]
    if missing:
        raise BridgeError("bad_request", f"missing fields: {missing}")
    schema_version = body.get("schema_version")
    if schema_version not in UI_STATE_SCHEMA_VERSIONS:
        raise BridgeError("bad_request", "schema_version must be 1.0.0, 1.1.0, 1.2.0, or 1.3.0")
    client_id = check_token(
        _require_str(body.get("client_id"), field="client_id", max_length=CLIENT_ID_MAX),
        kind="client_id",
    )
    project_id = check_token(
        _require_str(body.get("project_id"), field="project_id"),
        kind="project_id",
    )
    if not isinstance(body.get("connected"), bool):
        raise BridgeError("bad_request", "connected must be a boolean")
    view_mode = body.get("view_mode")
    if view_mode not in VIEW_MODES:
        raise BridgeError("bad_request", "view_mode must be 2d or 3d")
    updated_at = _require_str(body.get("updated_at"), field="updated_at")
    drawing_raw = _nullable_str(body.get("drawing_id"), field="drawing_id")
    drawing_id = check_token(drawing_raw, kind="drawing_id") if drawing_raw else None
    snapshot: dict[str, Any] = {
        "schema_version": schema_version,
        "client_id": client_id,
        "project_id": project_id,
        "connected": bool(body.get("connected")),
        "view_mode": view_mode,
        "drawing_id": drawing_id,
        "updated_at": updated_at,
    }
    if "session_ref" in body:
        session_ref = _nullable_str(body.get("session_ref"), field="session_ref")
        if session_ref:
            check_token(session_ref, kind="session")
        snapshot["session_ref"] = session_ref
    if "region_id" in body:
        region_raw = _nullable_str(body.get("region_id"), field="region_id")
        snapshot["region_id"] = check_token(region_raw, kind="region_id") if region_raw else None
    if "render_kind" in body:
        kind = body.get("render_kind")
        if kind not in RENDER_KINDS:
            raise BridgeError("bad_request", "render_kind must be working_set, sheet, or unavailable")
        snapshot["render_kind"] = kind
    if "sheet_title" in body:
        snapshot["sheet_title"] = _nullable_str(body.get("sheet_title"), field="sheet_title")
    if "viewport" in body:
        snapshot["viewport"] = _validate_viewport(body.get("viewport"))
    if "readiness_3d" in body:
        snapshot["readiness_3d"] = _validate_readiness(body.get("readiness_3d"))
    if "last_command" in body:
        snapshot["last_command"] = _validate_last_command(body.get("last_command"))
    if "interaction_mode" in body:
        snapshot["interaction_mode"] = _require_enum(
            body.get("interaction_mode"), field="interaction_mode", allowed=INTERACTION_MODES,
        )
    if "interaction_tool" in body:
        snapshot["interaction_tool"] = _require_enum(
            body.get("interaction_tool"), field="interaction_tool", allowed=INTERACTION_TOOLS,
        )
    if "active_object" in body:
        snapshot["active_object"] = _validate_active_object(body.get("active_object"))
    if "selection_region" in body:
        snapshot["selection_region"] = _validate_selection_region(body.get("selection_region"))
    if "rotation" in body:
        snapshot["rotation"] = _validate_rotation(body.get("rotation"))
    if "display_mode" in body:
        snapshot["display_mode"] = _require_enum(
            body.get("display_mode"), field="display_mode", allowed=DISPLAY_MODES,
        )
    if "plan_check" in body:
        snapshot["plan_check"] = _validate_plan_check(body.get("plan_check"))
    if "finding_overlay" in body:
        snapshot["finding_overlay"] = _validate_finding_overlay(body.get("finding_overlay"))
    if schema_version == "1.0.0":
        snapshot.setdefault("interaction_mode", "shower")
        snapshot.setdefault("interaction_tool", "pick")
        snapshot.setdefault("active_object", None)
        snapshot.setdefault("selection_region", None)
    snapshot.setdefault("rotation", 0)
    snapshot.setdefault("display_mode", _default_display_mode(snapshot))
    _enforce_interaction_invariants(snapshot)
    return snapshot


def _validate_viewport(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise BridgeError("bad_request", "viewport must be an object")
    extra = set(value) - set(VIEWPORT_REQUIRED)
    if extra:
        raise BridgeError("bad_request", f"unknown viewport fields: {sorted(extra)}")
    missing = [key for key in VIEWPORT_REQUIRED if key not in value]
    if missing:
        raise BridgeError("bad_request", f"viewport missing fields: {missing}")
    zoom = value.get("zoom")
    if not _is_number(zoom) or float(zoom) < ZOOM_MIN or float(zoom) > ZOOM_MAX:
        raise BridgeError("bad_request", f"viewport.zoom must be {ZOOM_MIN}-{ZOOM_MAX}")
    if not _is_number(value.get("pan_x")) or not _is_number(value.get("pan_y")):
        raise BridgeError("bad_request", "viewport.pan_x and pan_y must be numbers")
    return {
        "zoom": float(zoom),
        "pan_x": float(value["pan_x"]),
        "pan_y": float(value["pan_y"]),
    }


def _validate_readiness(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise BridgeError("bad_request", "readiness_3d must be an object")
    extra = set(value) - set(READINESS_REQUIRED)
    if extra:
        raise BridgeError("bad_request", f"unknown readiness_3d fields: {sorted(extra)}")
    missing = [key for key in READINESS_REQUIRED if key not in value]
    if missing:
        raise BridgeError("bad_request", f"readiness_3d missing fields: {missing}")
    if not isinstance(value.get("ready"), bool) or not isinstance(value.get("interactive"), bool):
        raise BridgeError("bad_request", "readiness_3d.ready and interactive must be booleans")
    codes = value.get("reason_codes")
    if not isinstance(codes, list) or any(
        not isinstance(item, str) or not item.strip() for item in codes
    ):
        raise BridgeError("bad_request", "readiness_3d.reason_codes must be non-empty strings")
    return {
        "ready": bool(value["ready"]),
        "interactive": bool(value["interactive"]),
        "reason_codes": [str(item) for item in codes],
    }


def _validate_last_command(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise BridgeError("bad_request", "last_command must be an object or null")
    extra = set(value) - {"request_id", "status", "reason_code"}
    if extra:
        raise BridgeError("bad_request", f"unknown last_command fields: {sorted(extra)}")
    missing = [key for key in LAST_COMMAND_REQUIRED if key not in value]
    if missing:
        raise BridgeError("bad_request", f"last_command missing fields: {missing}")
    request_id = _require_str(value.get("request_id"), field="last_command.request_id")
    status = value.get("status")
    if status not in COMMAND_STATUSES:
        raise BridgeError("bad_request", "last_command.status is not in the closed set")
    payload: dict[str, Any] = {"request_id": request_id, "status": status}
    if "reason_code" in value:
        payload["reason_code"] = _nullable_str(value.get("reason_code"), field="reason_code")
    return payload


def _validate_plan_check(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise BridgeError("bad_request", "plan_check must be an object or null")
    extra = set(value) - PLAN_CHECK_KEYS
    if extra:
        raise BridgeError("bad_request", f"unknown plan_check fields: {sorted(extra)}")
    missing = [key for key in PLAN_CHECK_REQUIRED if key not in value]
    if missing:
        raise BridgeError("bad_request", f"plan_check missing fields: {missing}")
    if "findings" in value:
        raise BridgeError("bad_request", "plan_check must not include findings")
    finding_count = value.get("finding_count")
    p0_count = value.get("p0_count")
    if isinstance(finding_count, bool) or not isinstance(finding_count, int) or finding_count < 0:
        raise BridgeError("bad_request", "plan_check.finding_count must be a non-negative integer")
    if isinstance(p0_count, bool) or not isinstance(p0_count, int) or p0_count < 0:
        raise BridgeError("bad_request", "plan_check.p0_count must be a non-negative integer")
    return {
        "plan_filename": _nullable_str(value.get("plan_filename"), field="plan_check.plan_filename"),
        "inbox_entry_id": _nullable_str(value.get("inbox_entry_id"), field="plan_check.inbox_entry_id"),
        "finding_count": finding_count,
        "p0_count": p0_count,
        "active_finding_id": _nullable_str(
            value.get("active_finding_id"), field="plan_check.active_finding_id",
        ),
    }


def _validate_finding_overlay(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise BridgeError("bad_request", "finding_overlay must be an object or null")
    if "findings" in value or "items" in value:
        raise BridgeError("bad_request", "finding_overlay must not include findings")
    extra = set(value) - FINDING_OVERLAY_KEYS
    if extra:
        raise BridgeError("bad_request", f"unknown finding_overlay fields: {sorted(extra)}")
    drawing_raw = _nullable_str(value.get("drawing_id"), field="finding_overlay.drawing_id")
    visible = value.get("visible", True)
    if not isinstance(visible, bool):
        raise BridgeError("bad_request", "finding_overlay.visible must be a boolean")
    shown = value.get("shown_finding_ids", [])
    if not isinstance(shown, list) or any(
        not isinstance(item, str) or not item.strip() or len(item) > FINDING_ID_MAX
        for item in shown
    ):
        raise BridgeError(
            "bad_request", "finding_overlay.shown_finding_ids must be non-empty strings",
        )
    if len(shown) > FINDING_OVERLAY_MAX_IDS:
        raise BridgeError(
            "bad_request",
            f"finding_overlay.shown_finding_ids exceeds {FINDING_OVERLAY_MAX_IDS} items",
        )
    return {
        "drawing_id": check_token(drawing_raw, kind="drawing_id") if drawing_raw else None,
        "visible": visible,
        "shown_finding_ids": [item.strip() for item in shown],
        "active_finding_id": _nullable_str(
            value.get("active_finding_id"),
            field="finding_overlay.active_finding_id",
            max_length=FINDING_ID_MAX,
        ),
        "revealed_request_id": _nullable_str(
            value.get("revealed_request_id"),
            field="finding_overlay.revealed_request_id",
            max_length=OBJECT_ID_MAX,
        ),
    }


def _validate_rotation(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value not in ROTATIONS:
        raise BridgeError("bad_request", "rotation must be 0, 90, 180, or 270")
    return value


def _default_display_mode(snapshot: Mapping[str, Any]) -> str:
    if snapshot.get("view_mode") == "3d":
        return "building"
    mode = snapshot.get("interaction_mode")
    if mode in {"shower", "interactor"}:
        return str(mode)
    return "shower"


def _require_enum(value: Any, *, field: str, allowed: frozenset[str]) -> str:
    if value not in allowed:
        raise BridgeError("bad_request", f"{field} must be one of {sorted(allowed)}")
    return str(value)


def _blank_to_null(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def _enforce_interaction_invariants(snapshot: Mapping[str, Any]) -> None:
    active = snapshot.get("active_object")
    region = snapshot.get("selection_region")
    if active is not None and region is not None:
        raise BridgeError(
            "bad_request",
            "active_object and selection_region are mutually exclusive",
        )


def _validate_bbox(value: Any, *, field: str) -> list[float] | None:
    if value is None:
        return None
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        raise BridgeError("bad_request", f"{field} must be four numbers or null")
    if any(not _is_number(item) for item in value):
        raise BridgeError("bad_request", f"{field} must be four numbers or null")
    return [float(item) for item in value]


def _validate_point(value: Any, *, field: str) -> list[float] | None:
    """Where inside the entity the user clicked, in the bbox's own frame.

    An axis line's bbox centre is its midpoint, which is nowhere near most of
    the clicks that land on it, so a pick that carries only a bbox cannot say
    which grid intersection was meant.
    """

    if value is None:
        return None
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise BridgeError("bad_request", f"{field} must be two numbers or null")
    if any(not _is_number(item) for item in value):
        raise BridgeError("bad_request", f"{field} must be two numbers or null")
    return [float(item) for item in value]


def _path_safe_id(value: Any, *, field: str, max_length: int) -> str | None:
    text = _nullable_str(value, field=field)
    if text is None or not text.strip():
        return None
    if ".." in text or "/" in text or "\\" in text:
        raise BridgeError("bad_request", f"{field} must not be a path")
    if len(text) > max_length:
        raise BridgeError("bad_request", f"{field} exceeds {max_length} characters")
    return text


def _building_object_ids(value: Any) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise BridgeError("bad_request", "active_object.building_object_ids must be an array")
    if len(value) > BUILDING_OBJECT_IDS_MAX:
        raise BridgeError(
            "bad_request",
            f"active_object.building_object_ids exceeds {BUILDING_OBJECT_IDS_MAX} items",
        )
    ids: list[str] = []
    seen: set[str] = set()
    for index, item in enumerate(value):
        token = _path_safe_id(
            item,
            field=f"active_object.building_object_ids[{index}]",
            max_length=OBJECT_ID_MAX,
        )
        if not token or token in seen:
            continue
        seen.add(token)
        ids.append(token)
    return ids


def _validate_active_object(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise BridgeError("bad_request", "active_object must be an object or null")
    extra = set(value) - ACTIVE_OBJECT_KEYS
    if extra:
        raise BridgeError("bad_request", f"unknown active_object fields: {sorted(extra)}")
    missing = [key for key in ACTIVE_OBJECT_REQUIRED if key not in value]
    if missing:
        raise BridgeError("bad_request", f"active_object missing fields: {missing}")
    object_id = _require_str(
        value.get("object_id"), field="active_object.object_id",
        max_length=OBJECT_ID_MAX,
    )
    namespace = _require_enum(
        value.get("object_namespace"),
        field="active_object.object_namespace",
        allowed=OBJECT_NAMESPACES,
    )
    drawing_raw = _require_str(value.get("drawing_id"), field="active_object.drawing_id", min_length=0)
    if namespace == "scene_object" and not drawing_raw.strip():
        drawing_id = ""
    else:
        drawing_id = check_token(drawing_raw, kind="drawing_id")
    handle = _blank_to_null(_nullable_str(value.get("handle"), field="active_object.handle")) if "handle" in value else None
    instance_id = _blank_to_null(
        _nullable_str(value.get("instance_id"), field="active_object.instance_id")
    ) if "instance_id" in value else None
    if namespace == "cad_entity":
        match = CAD_ENTITY_OBJECT_ID.fullmatch(object_id)
        if match is None:
            raise BridgeError(
                "bad_request",
                "active_object.object_id must be cad-entity:{drawing_id}:{handle|instance_id}",
            )
        id_drawing, suffix = match.group(1), match.group(2)
        if id_drawing != drawing_id:
            raise BridgeError(
                "bad_request",
                "active_object.object_id drawing_id does not match active_object.drawing_id",
            )
        expected = instance_id or handle
        if expected is not None and suffix != expected:
            raise BridgeError(
                "bad_request",
                "active_object.object_id must use instance_id or handle as the suffix",
            )
    payload: dict[str, Any] = {
        "object_id": object_id,
        "object_namespace": namespace,
        "drawing_id": drawing_id,
    }
    if "region_id" in value:
        region_raw = _blank_to_null(_nullable_str(value.get("region_id"), field="active_object.region_id"))
        payload["region_id"] = check_token(region_raw, kind="region_id") if region_raw else None
    if "handle" in value:
        payload["handle"] = handle
    if "instance_id" in value:
        payload["instance_id"] = instance_id
    if "dxf" in value:
        payload["dxf"] = _nullable_str(value.get("dxf"), field="active_object.dxf")
    if "kind" in value:
        payload["kind"] = _require_enum(
            value.get("kind"), field="active_object.kind", allowed=OBJECT_KINDS,
        )
    if "bbox" in value:
        payload["bbox"] = _validate_bbox(value.get("bbox"), field="active_object.bbox")
    if "point" in value:
        payload["point"] = _validate_point(value.get("point"), field="active_object.point")
    if "label" in value:
        payload["label"] = _nullable_str(
            value.get("label"), field="active_object.label",
        )
        if payload["label"] is not None and len(payload["label"]) > LABEL_MAX:
            raise BridgeError("bad_request", f"active_object.label exceeds {LABEL_MAX} characters")
    if "fact_ref" in value:
        fact_ref = _nullable_str(value.get("fact_ref"), field="active_object.fact_ref")
        if fact_ref is not None:
            raise BridgeError("bad_request", "active_object.fact_ref must be null in this wave")
        payload["fact_ref"] = None
    if "scene_object_id" in value:
        scene_id = _nullable_str(
            value.get("scene_object_id"), field="active_object.scene_object_id",
        )
        if scene_id is not None and len(scene_id) > SCENE_OBJECT_ID_MAX:
            raise BridgeError(
                "bad_request",
                f"active_object.scene_object_id exceeds {SCENE_OBJECT_ID_MAX} characters",
            )
        payload["scene_object_id"] = scene_id
    if "solid_id" in value:
        payload["solid_id"] = _path_safe_id(
            value.get("solid_id"), field="active_object.solid_id", max_length=SOLID_ID_MAX,
        )
    if "building_object_ids" in value:
        payload["building_object_ids"] = _building_object_ids(value.get("building_object_ids"))
    return payload


def _validate_selection_region(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise BridgeError("bad_request", "selection_region must be an object or null")
    extra = set(value) - SELECTION_REGION_KEYS
    if extra:
        raise BridgeError("bad_request", f"unknown selection_region fields: {sorted(extra)}")
    missing = [key for key in SELECTION_REGION_REQUIRED if key not in value]
    if missing:
        raise BridgeError("bad_request", f"selection_region missing fields: {missing}")
    for field in ("xmin", "ymin", "xmax", "ymax"):
        if not _is_number(value.get(field)):
            raise BridgeError("bad_request", f"selection_region.{field} must be a number")
    xmin = float(value["xmin"])
    ymin = float(value["ymin"])
    xmax = float(value["xmax"])
    ymax = float(value["ymax"])
    if xmax < xmin or ymax < ymin:
        raise BridgeError("bad_request", "selection_region must have xmax>=xmin and ymax>=ymin")
    if value.get("frame") != "world":
        raise BridgeError("bad_request", "selection_region.frame must be world")
    payload: dict[str, Any] = {
        "xmin": xmin,
        "ymin": ymin,
        "xmax": xmax,
        "ymax": ymax,
        "frame": "world",
    }
    if "drawing_id" in value:
        drawing_raw = _blank_to_null(_nullable_str(value.get("drawing_id"), field="selection_region.drawing_id"))
        payload["drawing_id"] = check_token(drawing_raw, kind="drawing_id") if drawing_raw else None
    if "region_id" in value:
        region_raw = _blank_to_null(_nullable_str(value.get("region_id"), field="selection_region.region_id"))
        payload["region_id"] = check_token(region_raw, kind="region_id") if region_raw else None
    if "render_kind" in value:
        payload["render_kind"] = _require_enum(
            value.get("render_kind"),
            field="selection_region.render_kind",
            allowed=SELECTION_RENDER_KINDS,
        )
    return payload


class UiStateRegistry:
    """Authoritative per-project UI snapshot. One window: latest write wins."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._snapshots: dict[str, dict[str, Any]] = {}

    def get(self, project_id: str) -> dict[str, Any] | None:
        token = check_token(project_id, kind="project_id")
        with self._lock:
            current = self._snapshots.get(token)
            return dict(current) if current is not None else None

    def put(self, snapshot: Mapping[str, Any]) -> dict[str, Any]:
        cleaned = validate_ui_state(snapshot)
        project_id = cleaned["project_id"]
        incoming_at = cleaned["updated_at"]
        with self._lock:
            existing = self._snapshots.get(project_id)
            if existing is not None and _is_stale(incoming_at, existing.get("updated_at")):
                return {"accepted": False, "updated_at": existing["updated_at"]}
            for key in CARRY_FORWARD_KEYS:
                if key not in cleaned and existing is not None and key in existing:
                    # Older clients omit the 1.2.0/1.3.0 blocks; that means "unknown", not "empty".
                    cleaned[key] = existing[key]
            self._snapshots[project_id] = dict(cleaned)
        return {"accepted": True, "updated_at": incoming_at}

    def apply_ack(
        self,
        project_id: str,
        *,
        request_id: str,
        status: str,
        reason_code: str | None,
    ) -> dict[str, Any] | None:
        token = check_token(project_id, kind="project_id")
        last_command = {
            "request_id": request_id,
            "status": status,
            "reason_code": reason_code,
        }
        with self._lock:
            current = self._snapshots.get(token)
            if current is None:
                return None
            updated = dict(current)
            updated["last_command"] = last_command
            updated["updated_at"] = utc_now()
            self._snapshots[token] = updated
            return dict(updated)


def _is_stale(incoming: str, stored: Any) -> bool:
    left = _parse_ts(incoming)
    right = _parse_ts(str(stored or ""))
    if left is None or right is None:
        return False
    return left < right


@dataclass
class CommandRecord:
    request_id: str
    project_id: str
    command: dict[str, Any]
    status: str = "accepted"
    reason_code: str | None = None
    created_at: str = field(default_factory=utc_now)


@dataclass
class _Subscriber:
    project_id: str
    client_id: str
    queue: queue.Queue
    connected_at: str = field(default_factory=utc_now)


class DisplayCommandBus:
    """Per-subscriber queues. ``request_id`` → ``CommandRecord``."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subscribers: dict[tuple[str, str], _Subscriber] = {}
        self._records: dict[str, CommandRecord] = {}

    def subscribe(self, project_id: str, client_id: str) -> queue.Queue:
        project = check_token(project_id, kind="project_id")
        client = check_token(client_id, kind="client_id")
        key = (project, client)
        incoming: queue.Queue = queue.Queue()
        with self._lock:
            previous = self._subscribers.get(key)
            self._subscribers[key] = _Subscriber(
                project_id=project, client_id=client, queue=incoming,
            )
        if previous is not None:
            try:
                previous.queue.put_nowait(None)
            except queue.Full:
                pass
        return incoming

    def unsubscribe(
        self,
        project_id: str,
        client_id: str,
        subscribed: queue.Queue | None = None,
    ) -> None:
        key = (project_id, client_id)
        with self._lock:
            current = self._subscribers.get(key)
            if current is None:
                return
            if subscribed is not None and current.queue is not subscribed:
                return
            self._subscribers.pop(key, None)

    def subscriber_count(self, project_id: str) -> int:
        token = check_token(project_id, kind="project_id")
        with self._lock:
            return sum(1 for key in self._subscribers if key[0] == token)

    def total_subscribers(self) -> int:
        with self._lock:
            return len(self._subscribers)

    def get_record(self, request_id: str) -> CommandRecord | None:
        with self._lock:
            record = self._records.get(request_id)
            return record if record is None else CommandRecord(
                request_id=record.request_id,
                project_id=record.project_id,
                command=dict(record.command),
                status=record.status,
                reason_code=record.reason_code,
                created_at=record.created_at,
            )

    def enqueue(self, command: Mapping[str, Any]) -> CommandRecord:
        payload = dict(command)
        request_id = str(payload.get("request_id") or "").strip()
        project_id = check_token(str(payload.get("project_id") or ""), kind="project_id")
        if not request_id:
            raise BridgeError("bad_request", "request_id is required")
        record = CommandRecord(
            request_id=request_id,
            project_id=project_id,
            command=payload,
            status="accepted",
        )
        with self._lock:
            self._records[request_id] = record
            targets = [
                item.queue
                for item in self._subscribers.values()
                if item.project_id == project_id
            ]
        for target in targets:
            target.put(payload)
        return record

    def ack(self, request_id: str, status: str, reason_code: str | None) -> CommandRecord:
        token = str(request_id or "").strip()
        if not token:
            raise BridgeError("bad_request", "request_id is required")
        if status not in ACK_STATUSES:
            raise BridgeError("bad_request", "status must be applied or failed")
        with self._lock:
            record = self._records.get(token)
            if record is None:
                raise BridgeError("not_found", f"unknown request_id: {request_id}")
            record.status = status
            record.reason_code = reason_code
            return CommandRecord(
                request_id=record.request_id,
                project_id=record.project_id,
                command=dict(record.command),
                status=record.status,
                reason_code=record.reason_code,
                created_at=record.created_at,
            )


class DisplayHub:
    """Process-local singleton: registry + bus + read-only compiler outputs."""

    def __init__(
        self,
        *,
        outputs_dir: Path,
        cache_root: Path,
        projects_root: Path | None = None,
    ) -> None:
        self.outputs_dir = Path(outputs_dir)
        self.cache_root = Path(cache_root)
        self.projects_root = Path(projects_root) if projects_root is not None else None
        self.registry = UiStateRegistry()
        self.bus = DisplayCommandBus()
        self._port = BridgeDisplayPort(self)

    def port(self) -> "BridgeDisplayPort":
        return self._port

    def accept_state(self, body: Mapping[str, Any]) -> dict[str, Any]:
        return self.registry.put(body)

    def get_state(self, project_id: str) -> dict[str, Any] | None:
        return self.registry.get(project_id)

    def accept_ack(self, body: Mapping[str, Any]) -> dict[str, Any]:
        extra = set(body) - {"request_id", "client_id", "status", "reason_code"}
        if extra:
            raise BridgeError("bad_request", f"unknown fields: {sorted(extra)}")
        request_id = _require_str(body.get("request_id"), field="request_id")
        check_token(_require_str(body.get("client_id"), field="client_id", max_length=CLIENT_ID_MAX), kind="client_id")
        status = body.get("status")
        if status not in ACK_STATUSES:
            raise BridgeError("bad_request", "status must be applied or failed")
        reason = body.get("reason_code")
        if reason is not None and not isinstance(reason, str):
            raise BridgeError("bad_request", "reason_code must be a string or null")
        reason_code = reason if isinstance(reason, str) and reason.strip() else None
        record = self.bus.ack(request_id, str(status), reason_code)
        self.registry.apply_ack(
            record.project_id,
            request_id=request_id,
            status=str(status),
            reason_code=reason_code,
        )
        return {"request_id": request_id, "status": status}


class BridgeDisplayPort:
    """Live hub adapter. WP-1 executors depend only on this surface."""

    def __init__(self, hub: DisplayHub) -> None:
        self._hub = hub
        self._source_hashes: dict[Path, tuple[tuple[int, int, int] | None, str]] = {}
        self._source_hashes_lock = threading.Lock()

    def get_state(self, project_id: str) -> Mapping[str, Any] | None:
        try:
            return self._hub.registry.get(project_id)
        except BridgeError:
            return None

    def subscriber_count(self, project_id: str) -> int:
        try:
            return self._hub.bus.subscriber_count(project_id)
        except BridgeError:
            return 0

    def get_digest(self, project_id: str) -> Mapping[str, Any] | None:
        root = self._hub.projects_root
        if root is None:
            return None
        try:
            token = check_token(project_id, kind="project_id")
        except BridgeError:
            return None
        layout_root = root / token
        digest_path = layout_root / "views" / "project-digest.json"
        ground_path = layout_root / "ground" / "facts.jsonl"
        if not digest_path.is_file():
            return None
        try:
            payload = json.loads(digest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(payload, Mapping):
            return None
        try:
            if str(payload.get("source_revision_hash") or "") != self._source_hash(ground_path):
                return None
        except Exception:
            return None
        return dict(payload)

    def _source_hash(self, ground_path: Path) -> str:
        """``digest_source_hash`` of the Ground at ``ground_path``, kept while ``facts.jsonl`` keeps
        its size, mtime and inode (a Ground write appends to it), asked by ``ui.show_sheet`` (5 s
        host timeout) on every call. Every extractor call appends, so the hash is read on as the
        stream grows (``digest.ground_intake_hash``) instead of from a full pass: seconds on a
        real project, beyond the UI tools' timeouts on a loaded machine."""

        from cdm_ir.vnext import digest

        stamp = _file_stamp(ground_path)
        with self._source_hashes_lock:
            cached = self._source_hashes.get(ground_path)
        if cached is not None and cached[0] == stamp:
            return cached[1]
        value = digest.ground_intake_hash(ground_path)
        with self._source_hashes_lock:
            self._source_hashes[ground_path] = (stamp, value)
        return value

    def list_sheet_rows(self, project_id: str) -> Sequence[Mapping[str, Any]] | None:
        compiler = self._compiler_sheet_rows(project_id)
        digest = self.get_digest(project_id)
        if digest is not None and digest.get("sheets"):
            return _merge_digest_sheets(digest, compiler or ())
        return compiler

    def list_region_rows(
        self, project_id: str, drawing_id: str
    ) -> Sequence[Mapping[str, Any]] | None:
        digest = self.get_digest(project_id)
        if digest is not None:
            rows = [
                {
                    "region_id": item.get("region_id"),
                    "label": item.get("label"),
                    "in_count": item.get("in_count") or 0,
                    "bbox": item.get("bbox"),
                    "unit": item.get("unit"),
                }
                for item in (digest.get("regions") or ())
                if isinstance(item, Mapping)
                and str(item.get("drawing_id") or "") == drawing_id
            ]
            sheet_ids = {
                str(item.get("drawing_id") or "")
                for item in (digest.get("sheets") or ())
                if isinstance(item, Mapping)
            }
            if drawing_id in sheet_ids:
                return rows
        return self._compiler_region_rows(project_id, drawing_id)

    def _compiler_sheet_rows(self, project_id: str) -> list[dict[str, Any]] | None:
        try:
            payload = list_sheets(self._hub.outputs_dir, project_id)
        except BridgeError:
            return None
        rows: list[dict[str, Any]] = []
        for sheet in payload.get("sheets") or ():
            if not isinstance(sheet, Mapping):
                continue
            rows.append({
                "drawing_id": sheet.get("drawing_id"),
                "title": sheet.get("title"),
                "entity_count": sheet.get("entity_count"),
                "default_kind": sheet.get("default_kind"),
                "default_region_id": sheet.get("default_region_id"),
                "has_sheet_png": sheet.get("has_sheet_png"),
                "working_set_count": sheet.get("working_set_count"),
                "sheet_id": sheet.get("sheet_ref"),
            })
        return rows

    def _compiler_region_rows(
        self, project_id: str, drawing_id: str
    ) -> list[dict[str, Any]] | None:
        try:
            project_root(self._hub.outputs_dir, project_id)
            get_sheet(self._hub.outputs_dir, project_id, drawing_id)
            payload = list_regions(self._hub.outputs_dir, project_id, drawing_id)
        except BridgeError:
            return None
        rows: list[dict[str, Any]] = []
        for region in payload.get("regions") or ():
            if not isinstance(region, Mapping):
                continue
            rows.append({
                "region_id": region.get("region_id"),
                "label": region.get("label"),
                "in_count": region.get("in_count"),
            })
        return rows

    def render_sheet(
        self,
        project_id: str,
        drawing_id: str,
        *,
        region_id: str | None,
        render_kind: str,
        dpi: int = DEFAULT_DPI,
    ) -> Mapping[str, Any]:
        try:
            get_sheet(self._hub.outputs_dir, project_id, drawing_id)
        except BridgeError as error:
            return _status_result(_port_reason(error, fallback="unknown_sheet"))
        kind = render_kind
        if kind not in SHOW_RENDER_KINDS:
            return _status_result("renderer_unavailable", status="unavailable")
        resolved_region = region_id if kind == "working_set" else None
        if kind == "working_set" and not resolved_region:
            return _status_result("unknown_region")
        try:
            render_drawing(
                outputs_dir=self._hub.outputs_dir,
                cache_root=self._hub.cache_root,
                project_id=project_id,
                drawing_id=drawing_id,
                kind=kind,
                region_id=resolved_region,
                dpi=dpi,
            )
        except BridgeError as error:
            return _status_result(_port_reason(error, fallback="sheet_render_failed"))
        region_token = resolved_region if kind == "working_set" else "sheet"
        artifact_ref = (
            f"artifact:sheet-render:{ARTIFACT_PRODUCER}"
            f":{project_id}:{drawing_id}:{kind}:{region_token}:{dpi}"
        )
        return {
            "status": "ok",
            "reason_code": None,
            "artifact_ref": artifact_ref,
            "warnings": [],
        }

    def resolve_scene(
        self,
        project_id: str,
        scene_scope: str,
        artifact_ref: str | None = None,
    ) -> Mapping[str, Any]:
        from .scene import resolve_scene_package

        artifacts_root = None
        if self._hub.projects_root is not None:
            candidate = self._hub.projects_root / project_id
            if candidate.is_dir():
                artifacts_root = candidate
        return resolve_scene_package(
            outputs_dir=self._hub.outputs_dir,
            project_id=project_id,
            artifacts_root=artifacts_root,
            scene_scope=scene_scope,
            artifact_ref=artifact_ref,
        )

    def enqueue_show(self, command: Mapping[str, Any]) -> Mapping[str, Any]:
        payload = {key: value for key, value in dict(command).items() if key != "png_url"}
        payload.setdefault("action", SHOW_ACTION)
        project_id = str(payload.get("project_id") or "")
        if self.subscriber_count(project_id) == 0:
            return _blocked("frontend_not_connected")
        if not str(payload.get("request_id") or "").strip():
            return _blocked("invalid_input")
        if payload.get("action") not in DISPLAY_ACTIONS:
            return _blocked("unsupported_view_mode")
        try:
            self._hub.bus.enqueue(payload)
        except BridgeError:
            return _blocked("invalid_input")
        return {"status": "accepted", "reason_code": None, "command": payload}


class NullDisplayPort:
    """Fail-closed port for CLI and ``capability_registry()`` without a hub."""

    def __init__(
        self,
        *,
        outputs_dir: Path | None = None,
        cache_root: Path | None = None,
    ) -> None:
        self._inner: BridgeDisplayPort | None = None
        if outputs_dir is not None:
            cache = cache_root if cache_root is not None else Path(outputs_dir).parent / "desktop-cache"
            self._inner = DisplayHub(outputs_dir=outputs_dir, cache_root=cache).port()

    def get_state(self, project_id: str) -> Mapping[str, Any] | None:
        del project_id
        return None

    def subscriber_count(self, project_id: str) -> int:
        del project_id
        return 0

    def list_sheet_rows(self, project_id: str) -> Sequence[Mapping[str, Any]] | None:
        if self._inner is None:
            return None
        return self._inner.list_sheet_rows(project_id)

    def list_region_rows(
        self, project_id: str, drawing_id: str
    ) -> Sequence[Mapping[str, Any]] | None:
        if self._inner is None:
            return None
        return self._inner.list_region_rows(project_id, drawing_id)

    def render_sheet(
        self,
        project_id: str,
        drawing_id: str,
        *,
        region_id: str | None,
        render_kind: str,
        dpi: int = DEFAULT_DPI,
    ) -> Mapping[str, Any]:
        if self._inner is None:
            return {
                "status": "unavailable",
                "reason_code": "renderer_unavailable",
                "artifact_ref": None,
                "warnings": ["display port has no sheet renderer"],
            }
        return self._inner.render_sheet(
            project_id,
            drawing_id,
            region_id=region_id,
            render_kind=render_kind,
            dpi=dpi,
        )

    def enqueue_show(self, command: Mapping[str, Any]) -> Mapping[str, Any]:
        del command
        return {"status": "blocked", "reason_code": "frontend_not_connected"}


def _file_stamp(path: Path) -> tuple[int, int, int] | None:
    try:
        status = path.stat()
    except OSError:
        return None
    return (status.st_size, status.st_mtime_ns, status.st_ino)


def _merge_digest_sheets(
    digest: Mapping[str, Any], compiler: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    extras = {
        str(item.get("drawing_id") or ""): dict(item)
        for item in compiler if isinstance(item, Mapping)
    }
    rows: list[dict[str, Any]] = []
    for sheet in digest.get("sheets") or ():
        if not isinstance(sheet, Mapping):
            continue
        drawing_id = str(sheet.get("drawing_id") or "")
        base = extras.get(drawing_id, {})
        row = {
            "drawing_id": drawing_id,
            "title": sheet.get("title") or base.get("title") or drawing_id,
            "entity_count": base.get("entity_count") or 0,
            "default_kind": base.get("default_kind") or "unavailable",
            "default_region_id": base.get("default_region_id"),
            "has_sheet_png": bool(base.get("has_sheet_png")),
            "working_set_count": int(
                base.get("working_set_count") or sheet.get("region_count") or 0
            ),
            "sheet_id": base.get("sheet_id"),
        }
        if sheet.get("discipline"):
            row["discipline"] = sheet.get("discipline")
        rows.append(row)
    return rows


def _blocked(reason_code: str) -> dict[str, Any]:
    return {"status": "blocked", "reason_code": reason_code, "command": None}


def _status_result(reason: str, *, status: str | None = None) -> dict[str, Any]:
    mapped = status or (
        "unavailable" if reason in {"unknown_project", "renderer_unavailable", "sheet_render_failed"}
        else "blocked"
    )
    if reason == "invalid_input":
        mapped = "unavailable"
    return {
        "status": mapped,
        "reason_code": reason,
        "artifact_ref": None,
        "warnings": [],
    }


def _port_reason(error: BridgeError, *, fallback: str) -> str:
    if error.code == "not_found":
        message = error.message.casefold()
        if "project" in message:
            return "unknown_project"
        if "working set" in message or "region" in message:
            return "unknown_region"
        return "unknown_sheet"
    if error.code == "renderer_unavailable":
        return "renderer_unavailable"
    if error.code == "render_failed":
        return "sheet_render_failed"
    if error.code in {"bad_request", "path_escape"}:
        return "invalid_input"
    return fallback


__all__ = [
    "ACK_STATUSES",
    "HEARTBEAT_SECONDS",
    "UI_STATE_SCHEMA_VERSION",
    "UI_STATE_SCHEMA_VERSIONS",
    "BridgeDisplayPort",
    "CommandRecord",
    "DisplayCommandBus",
    "DisplayHub",
    "DisplayPort",
    "NullDisplayPort",
    "UiStateRegistry",
    "validate_ui_state",
]
