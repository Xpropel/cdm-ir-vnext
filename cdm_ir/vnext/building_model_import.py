"""Import compiler ``outputs/building-model`` objects through CommitEngine.

Never writes Canonical Ledger files directly. Each compiler object becomes
GroundFacts (geometry + text) plus an ObjectAssemblySpec that must pass the
10 gates before ``CommitEngine.commit_object`` records a revision.

Evidence contract for T10
-------------------------
Geometry GroundFact.value always includes:

- handles: instance CAD handles only (not shared sheet/table bags)
- cad_entities: ``cad:{handle}`` forms of those instance handles
- bbox: ``[xmin, ymin, xmax, ymax]`` in mm when compiler geometry exists
- compiler_object_id / compiler_object_type
- compiler_evidence_refs: instance handles only (T10 also indexes this field)
- compiler_evidence_refs_all: original compiler evidence_refs (preserved, not pickable)
- compiler_binding_ids: object_bindings.jsonl binding_id values
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cdm_ir.capabilities.models import GroundedAction, ObjectAssemblySpec, PropertyAssertion
from cdm_ir.governance import Issue
from cdm_ir.ground.models import GroundFact
from cdm_ir.kernel.contracts import RecordOrigin, RecordScope, RecordStatus, canonical_hash, stable_id
from cdm_ir.ledger.models import CanonicalObjectRevision, GeometryBinding, PropertyRevision, pick_latest_revision
from cdm_ir.validation.engine import VALIDATION_ORDER
from cdm_ir.vnext.runtime import ProjectRuntime

_TYPE_MAP: dict[str, str] = {
    "ColumnRun": "column",
    "ColumnDesignSegment": "column",
    "ColumnType": "column",
    "BeamInstance": "beam",
    "BeamDesignSegment": "beam",
    "BeamType": "beam",
    "SlabInstance": "slab",
    "SlabType": "slab",
    "WallRun": "wall",
    "WallType": "wall",
    "Door": "Door",
    "DoorInstance": "Door",
    "DoorType": "Door",
    "Window": "Window",
    "WindowInstance": "Window",
    "WindowType": "Window",
    "OpeningInstance": "Opening",
    "OpeningType": "Opening",
    "Space": "Space",
}

_HANDLE_RE = re.compile(r"^[0-9A-Fa-f]{3,12}$")
_SKIP_REF_PREFIXES = (
    "evidence:",
    "occurrence:",
    "storey:",
    "annotation:",
    "assertion:",
    "observation:",
    "level:",
    "level-alias:",
)
_BINDING_REF_KEYS = (
    "object_id",
    "column_run_ref",
    "column_design_segment_ref",
    "column_type_ref",
    "beam_instance_ref",
    "beam_design_segment_ref",
    "beam_type_ref",
    "slab_instance_ref",
    "slab_type_ref",
    "wall_run_ref",
    "instance_ref",
    "type_ref",
    "candidate_group_ref",
)
_SCHEMA_DIR = Path(__file__).resolve().parents[2] / "schemas" / "vnext"
_PRODUCER = "building-model-importer"
_PRODUCER_VERSION = "1.1.0"
QUALITY_STAMP = "t21-v5"
_SHARED_HANDLE_OWNERS = 6
_TYPE_CATALOG = frozenset({
    "ColumnType", "BeamType", "SlabType", "WallType",
    "DoorType", "WindowType", "OpeningType",
})
_DESIGN_SEGMENTS = frozenset({"ColumnDesignSegment", "BeamDesignSegment"})
_INSTANCE_TYPES = frozenset({
    "ColumnRun", "BeamInstance", "SlabInstance", "WallRun",
    "Door", "DoorInstance", "Window", "WindowInstance", "OpeningInstance", "Space",
})
# Door/Window sit in the same CAD hole as OpeningInstance. That is not a
# sheet/table bag; dropping those handles made every door unpickable.
_FAMILY_GROUPS = {
    "Door": "opening",
    "Window": "opening",
    "Opening": "opening",
}
_PARENT_REF_KEYS = ("column_run_ref", "beam_instance_ref", "slab_instance_ref", "wall_run_ref")
_INHERIT_REFS = (
    "column_run_ref",
    "column_type_ref",
    "beam_instance_ref",
    "beam_type_ref",
    "slab_instance_ref",
    "slab_type_ref",
    "wall_run_ref",
    "wall_type_ref",
    "door_type_ref",
    "window_type_ref",
    "opening_type_ref",
)
_MARK_RE = re.compile(r"\b([KG]Z\d+[A-Za-z0-9_-]*)\b", re.IGNORECASE)
_SECTION_RE = re.compile(r"(\d+(?:\.\d+)?)\s*[xX×]\s*(\d+(?:\.\d+)?)")
_MARK_REQUIRED = frozenset({
    "column", "beam", "slab", "wall", "Door", "Window", "Opening", "Space",
})
_SECTION_TYPES = frozenset({"column", "beam"})
_OPENING_TYPES = frozenset({"Door", "Window", "Opening"})


@dataclass
class ImportObjectResult:
    compiler_object_id: str
    compiler_object_type: str
    mapped_type: str
    decision: str
    object_revision_ref: str = ""
    issue_refs: list[str] = field(default_factory=list)
    error: str = ""


@dataclass
class BuildingModelImportReport:
    project_ref: str
    source_dir: str
    total: int = 0
    accepted: int = 0
    rejected: int = 0
    skipped: int = 0
    objects: list[ImportObjectResult] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "project_ref": self.project_ref,
            "source_dir": self.source_dir,
            "total": self.total,
            "accepted": self.accepted,
            "rejected": self.rejected,
            "skipped": self.skipped,
            "objects": [
                {
                    "compiler_object_id": item.compiler_object_id,
                    "compiler_object_type": item.compiler_object_type,
                    "mapped_type": item.mapped_type,
                    "decision": item.decision,
                    "object_revision_ref": item.object_revision_ref,
                    "issue_refs": list(item.issue_refs),
                    "error": item.error,
                }
                for item in self.objects
            ],
        }


def map_compiler_type(compiler_object_type: str) -> str | None:
    return _TYPE_MAP.get(str(compiler_object_type or "").strip())


def stable_key_for(mapped_type: str, compiler_object_id: str) -> str:
    return f"canonical:{mapped_type}:{compiler_object_id}"


def extract_handles(evidence_refs: list[Any]) -> list[str]:
    handles: list[str] = []
    seen: set[str] = set()
    for ref in evidence_refs:
        text = str(ref or "").strip()
        if not text or text.startswith(_SKIP_REF_PREFIXES):
            continue
        if text.startswith("cad:"):
            handle = text.split(":", 1)[1]
        elif "libredwg:" in text:
            handle = text.rsplit(":", 1)[-1]
        elif ":" not in text:
            handle = text
        else:
            continue
        if _HANDLE_RE.fullmatch(handle) and handle not in seen:
            seen.add(handle)
            handles.append(handle)
    return handles


def extract_marks(obj: dict[str, Any]) -> list[str]:
    marks: list[str] = []
    for item in obj.get("member_marks") or []:
        if isinstance(item, dict):
            text = str(item.get("text") or "").strip()
        else:
            text = str(item or "").strip()
        if text and text not in marks:
            marks.append(text)
    states = obj.get("property_states") or {}
    raw = str(obj.get("member_mark") or "").strip()
    if raw and raw not in marks:
        marks.append(raw)
    mark_state = states.get("member_mark") if isinstance(states, dict) else None
    if isinstance(mark_state, dict):
        for alt in mark_state.get("alternatives") or []:
            if isinstance(alt, dict):
                text = str(alt.get("text") or alt.get("value") or "").strip()
            else:
                text = str(alt or "").strip()
            if text and text not in marks:
                marks.append(text)
    return marks


def extract_profile(obj: dict[str, Any]) -> dict[str, float]:
    out: dict[str, float] = {}
    states = obj.get("property_states") or {}
    if not isinstance(states, dict):
        return out
    profile = states.get("profile")
    if not isinstance(profile, dict):
        return out
    for alt in profile.get("alternatives") or []:
        if not isinstance(alt, dict):
            continue
        for key in ("width", "depth", "height", "thickness"):
            raw = alt.get(key)
            if raw in (None, ""):
                continue
            try:
                out[key] = float(raw)
            except (TypeError, ValueError):
                continue
        if out:
            break
    return out


def _as_number(value: float) -> int | float:
    if float(value).is_integer():
        return int(value)
    return float(value)


def _xy(point: Any) -> tuple[float, float] | None:
    if not isinstance(point, (list, tuple)) or len(point) < 2:
        return None
    try:
        return float(point[0]), float(point[1])
    except (TypeError, ValueError):
        return None


def extract_bbox(obj: dict[str, Any], profile: dict[str, float] | None = None) -> list[float] | None:
    profile = profile or extract_profile(obj)
    width = float(profile.get("width") or profile.get("thickness") or 0.0)
    depth = float(profile.get("depth") or profile.get("height") or width or 0.0)
    half_w = (width or 200.0) / 2.0
    half_d = (depth or width or 200.0) / 2.0

    axis = obj.get("axis") if isinstance(obj.get("axis"), dict) else None
    if axis:
        start = _xy(axis.get("start"))
        end = _xy(axis.get("end"))
        if start and end:
            stroke = float(axis.get("double_line_width") or width or 200.0) / 2.0
            xs = (start[0], end[0])
            ys = (start[1], end[1])
            return [
                min(xs) - stroke, min(ys) - stroke,
                max(xs) + stroke, max(ys) + stroke,
            ]

    plan = obj.get("plan_geometry") if isinstance(obj.get("plan_geometry"), dict) else None
    if plan:
        start = _xy(plan.get("start"))
        end = _xy(plan.get("end"))
        if start and end:
            stroke = float(plan.get("width_mm") or width or 200.0) / 2.0
            xs = (start[0], end[0])
            ys = (start[1], end[1])
            return [
                min(xs) - stroke, min(ys) - stroke,
                max(xs) + stroke, max(ys) + stroke,
            ]

    placement = obj.get("placement") if isinstance(obj.get("placement"), dict) else None
    if placement:
        origin = _xy(placement.get("origin"))
        if origin:
            return [
                origin[0] - half_w, origin[1] - half_d,
                origin[0] + half_w, origin[1] + half_d,
            ]
    return None


def _bare_handles(evidence_refs: list[Any]) -> list[str]:
    handles: list[str] = []
    seen: set[str] = set()
    for ref in evidence_refs:
        text = str(ref or "").strip()
        if ":" in text:
            continue
        if _HANDLE_RE.fullmatch(text) and text not in seen:
            seen.add(text)
            handles.append(text)
    return handles


def extract_instance_handles(
    obj: dict[str, Any],
    corpus_freq: dict[str, int] | None = None,
) -> list[str]:
    """Per-object pick handles. Catalog types get none. Shared bags are dropped."""
    compiler_type = str(obj.get("object_type") or "")
    if compiler_type in _TYPE_CATALOG or compiler_type in _DESIGN_SEGMENTS:
        return []
    freq = corpus_freq or {}

    def _keep(handles: list[str]) -> list[str]:
        filtered = [item for item in handles if freq.get(item, 1) < _SHARED_HANDLE_OWNERS]
        return filtered or handles

    source_refs = obj.get("source_entity_refs") or []
    from_source = extract_handles(source_refs if isinstance(source_refs, list) else [])
    if from_source:
        return _keep(from_source)

    axis = obj.get("axis") if isinstance(obj.get("axis"), dict) else None
    if axis:
        from_axis = extract_handles(axis.get("evidence_refs") or [])
        if from_axis:
            return _keep(from_axis)

    evidence = obj.get("evidence_refs") or []
    bare = _bare_handles(evidence if isinstance(evidence, list) else [])
    if bare:
        return _keep(bare)
    return []


def build_instance_handle_index(objects: list[dict[str, Any]]) -> dict[str, list[str]]:
    freq: Counter[str] = Counter()
    for obj in objects:
        for handle in extract_handles(obj.get("evidence_refs") or []):
            freq[handle] += 1
    index: dict[str, list[str]] = {}
    by_id = {str(obj.get("object_id") or ""): obj for obj in objects}
    for obj in objects:
        compiler_id = str(obj.get("object_id") or "")
        if not compiler_id:
            continue
        index[compiler_id] = extract_instance_handles(obj, freq)
    families_by_handle: dict[str, set[str]] = defaultdict(set)
    for compiler_id, handles in index.items():
        obj = by_id.get(compiler_id) or {}
        compiler_type = str(obj.get("object_type") or "")
        if compiler_type not in _INSTANCE_TYPES:
            continue
        family = map_compiler_type(compiler_type) or compiler_type
        family = _FAMILY_GROUPS.get(family, family)
        for handle in handles:
            families_by_handle[handle].add(family)
    cross_family = {
        handle for handle, families in families_by_handle.items() if len(families) > 1
    }
    for compiler_id, handles in list(index.items()):
        index[compiler_id] = [handle for handle in handles if handle not in cross_family]
    for obj in objects:
        compiler_id = str(obj.get("object_id") or "")
        if not compiler_id or index.get(compiler_id):
            continue
        for key in _PARENT_REF_KEYS:
            parent = str(obj.get(key) or "").strip()
            if parent and index.get(parent):
                index[compiler_id] = list(index[parent])
                break
    return index


def resolve_object_mark(
    obj: dict[str, Any],
    by_id: dict[str, dict[str, Any]],
    _seen: set[str] | None = None,
) -> str:
    seen = _seen if _seen is not None else set()
    compiler_id = str(obj.get("object_id") or "")
    if compiler_id:
        if compiler_id in seen:
            return ""
        seen.add(compiler_id)
    marks = extract_marks(obj)
    if marks:
        return marks[0]
    raw = str(obj.get("member_mark") or "").strip()
    if raw:
        return raw
    for key in _INHERIT_REFS:
        parent = by_id.get(str(obj.get(key) or ""))
        if parent:
            inherited = resolve_object_mark(parent, by_id, seen)
            if inherited:
                return inherited
    return ""


def resolve_column_mark(
    obj: dict[str, Any],
    by_id: dict[str, dict[str, Any]],
) -> str:
    return resolve_object_mark(obj, by_id)


@dataclass
class MarkResolution:
    mark: str = ""
    source: str = ""
    source_ref: str = ""
    rejected_run_mark: str = ""
    rejected_reason: str = ""
    schedule_section: tuple[int | float, int | float] | None = None
    segment_section: tuple[int | float, int | float] | None = None


def _schedule_section_from_value(value: dict[str, Any]) -> tuple[int | float, int | float] | None:
    pair = _section_pair(value.get("section_mm") or value.get("section"))
    if pair:
        return pair
    width = _as_optional_number(value.get("width_mm") or value.get("width"))
    depth = _as_optional_number(
        value.get("depth_mm") or value.get("depth") or value.get("height")
    )
    if width is not None and depth is not None:
        return width, depth
    return None


def schedule_section_for_mark(
    runtime: ProjectRuntime,
    mark: str,
    storey_ref: str = "",
) -> tuple[int | float, int | float] | None:
    rows = schedule_row_facts(runtime, mark)
    if storey_ref:
        needle = str(storey_ref).casefold()
        for fact in rows:
            value = fact.value if isinstance(fact.value, dict) else {}
            hay = " ".join(
                str(value.get(key) or "")
                for key in ("storey_ref", "storey", "drawing_id", "sheet_ref")
            ).casefold()
            if needle and needle in hay:
                pair = _schedule_section_from_value(value)
                if pair:
                    return pair
    for fact in rows:
        value = fact.value if isinstance(fact.value, dict) else {}
        pair = _schedule_section_from_value(value)
        if pair:
            return pair
    return None


def _profile_section(profile: dict[str, float]) -> tuple[int | float, int | float] | None:
    if "width" not in profile or "depth" not in profile:
        return None
    return _as_number(profile["width"]), _as_number(profile["depth"])


def _sections_match(
    left: tuple[int | float, int | float] | None,
    right: tuple[int | float, int | float] | None,
) -> bool:
    if left is None or right is None:
        return False
    return float(left[0]) == float(right[0]) and float(left[1]) == float(right[1])


def resolve_import_mark(
    obj: dict[str, Any],
    by_id: dict[str, dict[str, Any]],
    runtime: ProjectRuntime,
) -> MarkResolution:
    """Own mark always wins. ColumnDesignSegment inherits only if schedule section matches."""
    local = resolve_object_mark(obj, {})
    if local:
        return MarkResolution(mark=local, source="own", source_ref=str(obj.get("object_id") or ""))
    compiler_type = str(obj.get("object_type") or "")
    if compiler_type != "ColumnDesignSegment":
        inherited = resolve_object_mark(obj, by_id)
        if inherited:
            source_ref = ""
            source = "inherited_from_run"
            for key, label in (("column_run_ref", "inherited_from_run"), ("column_type_ref", "inherited_from_type")):
                parent = by_id.get(str(obj.get(key) or ""))
                if parent and resolve_object_mark(parent, by_id):
                    source_ref = str(parent.get("object_id") or "")
                    source = label
                    break
            return MarkResolution(mark=inherited, source=source, source_ref=source_ref)
        return MarkResolution()
    parent_mark = ""
    parent_ref = ""
    source = "inherited_from_run"
    for key, label in (("column_run_ref", "inherited_from_run"), ("column_type_ref", "inherited_from_type")):
        parent = by_id.get(str(obj.get(key) or ""))
        if not parent:
            continue
        inherited = resolve_object_mark(parent, by_id)
        if inherited:
            parent_mark = inherited
            parent_ref = str(parent.get("object_id") or "")
            source = label
            break
    if not parent_mark:
        return MarkResolution()
    segment_section = _profile_section(extract_profile(obj))
    schedule_section = schedule_section_for_mark(
        runtime,
        parent_mark,
        storey_ref=str(obj.get("storey_ref") or ""),
    )
    if _sections_match(segment_section, schedule_section):
        return MarkResolution(
            mark=parent_mark,
            source=source,
            source_ref=parent_ref,
            schedule_section=schedule_section,
            segment_section=segment_section,
        )
    reason = "schedule_section_conflict" if schedule_section else "schedule_section_missing"
    return MarkResolution(
        rejected_run_mark=parent_mark,
        rejected_reason=reason,
        source_ref=parent_ref,
        schedule_section=schedule_section,
        segment_section=segment_section,
    )


def _profile_with_inherit(
    obj: dict[str, Any],
    by_id: dict[str, dict[str, Any]] | None,
) -> dict[str, float]:
    profile = dict(extract_profile(obj))
    if not by_id:
        return profile
    seen: set[str] = {str(obj.get("object_id") or "")}
    for key in _INHERIT_REFS:
        parent = by_id.get(str(obj.get(key) or ""))
        if not parent:
            continue
        parent_id = str(parent.get("object_id") or "")
        if parent_id in seen:
            continue
        seen.add(parent_id)
        inherited = extract_profile(parent)
        for name, value in inherited.items():
            profile.setdefault(name, value)
    return profile


def schedule_row_facts(runtime: ProjectRuntime, mark: str) -> list[GroundFact]:
    if not mark:
        return []
    needle = mark.casefold()
    found: list[GroundFact] = []
    for item in runtime.ground.iter_records():
        if not isinstance(item, GroundFact) or item.fact_kind != "schedule_row":
            continue
        blob = json.dumps(item.value, ensure_ascii=False).casefold()
        if needle in blob:
            found.append(item)
    return found


def pingfa_mark_facts(runtime: ProjectRuntime, mark: str) -> list[GroundFact]:
    if not mark:
        return []
    needle = mark.casefold()
    found: list[GroundFact] = []
    for item in runtime.ground.iter_records():
        if not isinstance(item, GroundFact) or item.fact_kind != "pingfa_mark":
            continue
        value = item.value if isinstance(item.value, dict) else {}
        if str(value.get("mark") or "").casefold() != needle:
            continue
        if str(value.get("state") or "parsed") != "parsed":
            continue
        found.append(item)
    return found


def _as_optional_number(raw: Any) -> int | float | None:
    if raw in (None, ""):
        return None
    try:
        return _as_number(float(raw))
    except (TypeError, ValueError):
        return None


def _section_pair(raw: Any) -> tuple[int | float, int | float] | None:
    if isinstance(raw, (list, tuple)) and len(raw) >= 2:
        width = _as_optional_number(raw[0])
        depth = _as_optional_number(raw[1])
        if width is not None and depth is not None:
            return width, depth
        return None
    match = _SECTION_RE.search(str(raw or ""))
    if not match:
        return None
    return _as_number(float(match.group(1))), _as_number(float(match.group(2)))


def overlay_ground_properties(
    runtime: ProjectRuntime,
    mapped: str,
    mark: str,
    asserted: dict[str, Any],
) -> list[GroundFact]:
    """Cite T14/T16 schedule_row and T22 pingfa_mark; fill missing sizes only."""
    extra: list[GroundFact] = []
    if not mark:
        return extra
    if mapped in {"column", "Door", "Window", "Opening", "beam", "slab"}:
        extra.extend(schedule_row_facts(runtime, mark))
    if mapped == "beam":
        extra.extend(pingfa_mark_facts(runtime, mark))
    seen: set[str] = set()
    unique: list[GroundFact] = []
    for fact in extra:
        key = str(getattr(fact, "record_id", "") or fact.stable_key)
        if key in seen:
            continue
        seen.add(key)
        unique.append(fact)
        value = fact.value if isinstance(fact.value, dict) else {}
        if mapped in _OPENING_TYPES:
            width = _as_optional_number(value.get("width_mm"))
            height = _as_optional_number(value.get("height_mm"))
            if width is None or height is None:
                pair = _section_pair(value.get("section") or value.get("section_mm"))
                if pair:
                    width = width if width is not None else pair[0]
                    height = height if height is not None else pair[1]
            if width is not None:
                asserted.setdefault("width_mm", width)
            if height is not None:
                asserted.setdefault("height_mm", height)
        if mapped in _SECTION_TYPES or mapped == "slab":
            pair = _section_pair(
                value.get("section_mm") or value.get("section")
            )
            if pair:
                asserted.setdefault("width_mm", pair[0])
                asserted.setdefault("depth_mm", pair[1])
    return unique


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        payload = json.loads(line)
        if isinstance(payload, dict):
            rows.append(payload)
    return rows


def _schema_hashes() -> tuple[str, ...]:
    return tuple(
        canonical_hash(json.loads(( _SCHEMA_DIR / name).read_text(encoding="utf-8")))
        for name in ("grounded-action.schema.json", "object-assembly.schema.json")
    )


def _discipline(project_ref: str, objects: list[dict[str, Any]]) -> str:
    lowered = project_ref.lower()
    if "architecture" in lowered:
        return "architecture"
    if "structure" in lowered:
        return "structure"
    types = {str(item.get("object_type") or "") for item in objects}
    if types & {"WallRun", "Door", "DoorInstance", "Window", "WindowInstance", "OpeningInstance", "Space"}:
        return "architecture"
    return "structure"


def _binding_index(rows: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    index: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        seen: set[str] = set()
        for key in _BINDING_REF_KEYS:
            value = str(row.get(key) or "").strip()
            if value and value not in seen:
                seen.add(value)
                index[value].append(row)
    return index


def _existing_stable_keys(runtime: ProjectRuntime) -> set[str]:
    return {
        item.stable_key
        for item in runtime.ledger.iter_records()
        if isinstance(item, CanonicalObjectRevision)
    }


def _ground_by_key(runtime: ProjectRuntime) -> dict[str, GroundFact]:
    latest: dict[str, GroundFact] = {}
    for item in runtime.ground.iter_records():
        if not isinstance(item, GroundFact):
            continue
        previous = latest.get(item.stable_key)
        if previous is None or item.revision >= previous.revision:
            latest[item.stable_key] = item
    return latest


def _latest_object_revision(
    runtime: ProjectRuntime,
    stable_key: str,
) -> CanonicalObjectRevision | None:
    return pick_latest_revision(
        item
        for item in runtime.ledger.iter_records()
        if isinstance(item, CanonicalObjectRevision) and item.stable_key == stable_key
    )


def _latest_object_properties(runtime: ProjectRuntime, stable_key: str) -> dict[str, Any]:
    latest = _latest_object_revision(runtime, stable_key)
    if latest is None:
        return {}
    return {
        item.property_name: item.value
        for item in latest.properties
        if getattr(item, "value_state", "") != "retracted"
    }


def _latest_mark_property(runtime: ProjectRuntime, stable_key: str) -> PropertyRevision | None:
    return pick_latest_revision(
        item
        for item in runtime.ledger.iter_records()
        if isinstance(item, PropertyRevision)
        and item.property_name == "mark"
        and item.subject_ref == stable_key
    )


def _mark_chain_needs_heal(
    existing_mark: Any,
    mark: str,
    chain_tail: PropertyRevision | None,
) -> bool:
    """True when object latest has no mark but the PropertyRevision tail still holds one."""
    return bool(
        not existing_mark
        and not mark
        and chain_tail is not None
        and getattr(chain_tail, "value_state", "") != "retracted"
        and chain_tail.value
    )


def _object_geometry_fact_refs(
    runtime: ProjectRuntime,
    obj: CanonicalObjectRevision,
) -> set[str]:
    binding_ids = {
        str(item)
        for item in obj.geometry_binding_refs
        if item
    }
    refs: set[str] = set()
    if not binding_ids:
        return refs
    for item in runtime.ledger.iter_records():
        if not isinstance(item, GeometryBinding):
            continue
        item_id = str(item.record_id or item.to_record()["record_id"])
        if item_id not in binding_ids:
            continue
        refs.update(str(ref) for ref in item.geometry_fact_refs if ref)
    return refs


def _asserted_matches_existing(
    existing_props: dict[str, Any],
    asserted: dict[str, Any],
) -> bool:
    return existing_props == asserted


def _text_corpus(
    *,
    compiler_object_id: str,
    compiler_object_type: str,
    mapped_type: str,
    handles: list[str],
    marks: list[str],
    numbers: list[str],
    binding_ids: list[str],
    evidence_refs: list[str],
) -> str:
    parts = [
        compiler_object_id,
        compiler_object_type,
        mapped_type,
        *marks,
        *numbers,
        *handles,
        *[f"cad:{handle}" for handle in handles],
        *binding_ids,
        *evidence_refs,
    ]
    return " ".join(part for part in parts if part)


def _asserted_properties(
    *,
    mapped_type: str,
    compiler_id: str,
    profile: dict[str, float],
    mark: str = "",
) -> dict[str, Any]:
    props: dict[str, Any] = {"compiler_object_id": compiler_id}
    if mapped_type == "column":
        props["semantic_type"] = "column"
    if mark:
        props["mark"] = mark
    if mapped_type != "slab" and "width" in profile:
        props["width_mm"] = _as_number(profile["width"])
    if mapped_type in {"column", "beam"} and "depth" in profile:
        props["depth_mm"] = _as_number(profile["depth"])
    elif mapped_type == "slab" and "thickness" in profile:
        props["depth_mm"] = _as_number(profile["thickness"])
    if mapped_type in {"wall", "Opening", "Door", "Window"}:
        height = profile.get("height", profile.get("thickness", profile.get("depth")))
        if height is not None:
            props["height_mm"] = _as_number(height)
    return props


def enrich_compiler_properties(
    obj: dict[str, Any],
    mapped_type: str,
    props: dict[str, Any],
    by_id: dict[str, dict[str, Any]] | None = None,
    _seen: set[str] | None = None,
) -> dict[str, Any]:
    """Fill card fields from compiler object fields beyond profile alternatives."""
    thickness_dest = "depth_mm" if mapped_type == "slab" else "width_mm"
    for src, dest in (
        ("width_mm", "width_mm"),
        ("height_mm", "height_mm"),
        ("thickness_mm", thickness_dest),
    ):
        raw = obj.get(src)
        if raw in (None, "") or dest in props:
            continue
        parsed = _as_optional_number(raw)
        if parsed is not None:
            props[dest] = parsed
    if mapped_type == "wall" and "height_mm" not in props:
        parsed = _as_optional_number(obj.get("storey_height_m"))
        if parsed is not None:
            props["height_mm"] = _as_number(float(parsed) * 1000.0)
    if not by_id:
        return props
    seen = _seen if _seen is not None else set()
    compiler_id = str(obj.get("object_id") or "")
    if compiler_id:
        if compiler_id in seen:
            return props
        seen.add(compiler_id)
    for key in _INHERIT_REFS:
        parent = by_id.get(str(obj.get(key) or ""))
        if parent:
            enrich_compiler_properties(parent, mapped_type, props, by_id, seen)
    return props


def _next_fact(
    *,
    existing: GroundFact | None,
    stable_key: str,
    scope: RecordScope,
    fact_kind: str,
    value: dict[str, Any],
    source_hash: str,
    coordinate_system_ref: str | None = None,
    unit: str | None = None,
) -> tuple[GroundFact, bool]:
    if existing is not None and existing.value == value and existing.fact_kind == fact_kind:
        return existing, False
    revision = 1 if existing is None else existing.revision + 1
    supersedes = () if existing is None else (str(existing.to_record()["record_id"]),)
    fact = GroundFact(
        stable_key=stable_key,
        scope=scope,
        fact_kind=fact_kind,
        value=value,
        producer=_PRODUCER,
        producer_version=_PRODUCER_VERSION,
        source_revision_hash=source_hash,
        origin=RecordOrigin.DETERMINISTIC,
        revision=revision,
        supersedes_refs=supersedes,
        coordinate_system_ref=coordinate_system_ref,
        unit=unit,
    )
    return fact, existing is None or existing.value != value


def _section_label(pair: tuple[int | float, int | float] | None) -> str:
    if pair is None:
        return "unknown"
    return f"{pair[0]}x{pair[1]}"


def _make_facts(
    *,
    obj: dict[str, Any],
    mapped_type: str,
    bindings: list[dict[str, Any]],
    scope: RecordScope,
    existing: dict[str, GroundFact],
    handles: list[str],
    mark: str,
    by_id: dict[str, dict[str, Any]] | None = None,
    resolution: MarkResolution | None = None,
) -> tuple[GroundFact, GroundFact, bool]:
    compiler_id = str(obj.get("object_id") or "")
    compiler_type = str(obj.get("object_type") or "")
    evidence_refs = [str(item) for item in (obj.get("evidence_refs") or []) if item]
    marks = extract_marks(obj)
    if mark and mark not in marks:
        marks = [mark, *marks]
    profile = extract_profile(obj)
    bbox = extract_bbox(obj, profile)
    if bbox is None:
        for key in _PARENT_REF_KEYS:
            parent = (by_id or {}).get(str(obj.get(key) or ""))
            if parent:
                bbox = extract_bbox(parent, extract_profile(parent))
                if bbox:
                    break
    numbers = [str(_as_number(value)) for value in profile.values()]
    chain = [obj]
    if by_id:
        for key in _INHERIT_REFS:
            parent = by_id.get(str(obj.get(key) or ""))
            if parent:
                chain.append(parent)
    for source in chain:
        for key in ("width_mm", "height_mm", "thickness_mm"):
            parsed = _as_optional_number(source.get(key))
            if parsed is not None:
                numbers.append(str(parsed))
        storey_m = _as_optional_number(source.get("storey_height_m"))
        if storey_m is not None:
            numbers.append(str(_as_number(float(storey_m) * 1000.0)))
        for value in extract_profile(source).values():
            numbers.append(str(_as_number(value)))
    if bbox:
        numbers.extend(str(_as_number(item)) for item in bbox)
    binding_ids = [str(item.get("binding_id") or "") for item in bindings if item.get("binding_id")]
    source_hash = canonical_hash({
        "object_id": compiler_id,
        "quality": QUALITY_STAMP,
        "handles": handles,
        "bbox": bbox,
        "mark": mark,
        "mark_source": resolution.source if resolution else "",
        "content_hash": obj.get("content_hash"),
    })
    geom_key = f"ground:building-model:geometry:{compiler_id}"
    text_key = f"ground:building-model:text:{compiler_id}"
    geom_value = {
        "handles": handles,
        "cad_entities": [f"cad:{handle}" for handle in handles],
        "bbox": bbox,
        "compiler_object_id": compiler_id,
        "compiler_object_type": compiler_type,
        "compiler_evidence_refs": [f"cad:{handle}" for handle in handles],
        "compiler_evidence_refs_all": evidence_refs,
        "compiler_binding_ids": binding_ids,
        "marks": marks,
        "profile": profile,
        "storey_ref": obj.get("storey_ref"),
        "source_sheet_ref": obj.get("source_sheet_ref"),
    }
    if resolution and resolution.source:
        geom_value["mark_source"] = resolution.source
        if resolution.source_ref:
            geom_value["mark_source_ref"] = resolution.source_ref
    text_value = {
        "text": _text_corpus(
            compiler_object_id=compiler_id,
            compiler_object_type=compiler_type,
            mapped_type=mapped_type,
            handles=handles,
            marks=marks,
            numbers=numbers,
            binding_ids=binding_ids,
            evidence_refs=handles,
        ),
        "compiler_object_id": compiler_id,
        "mark": mark,
    }
    geom, geom_changed = _next_fact(
        existing=existing.get(geom_key),
        stable_key=geom_key,
        scope=scope,
        fact_kind="cad_geometry_profile",
        value=geom_value,
        source_hash=source_hash,
        coordinate_system_ref="wcs",
        unit="mm",
    )
    text, text_changed = _next_fact(
        existing=existing.get(text_key),
        stable_key=text_key,
        scope=scope,
        fact_kind="cad_text",
        value=text_value,
        source_hash=source_hash,
    )
    return geom, text, geom_changed or text_changed


def source_signature(source_dir: str | Path) -> str:
    """Cheap stamp of compiler building-model files for idempotent auto-import."""
    source = Path(source_dir)
    parts: list[str] = []
    for name in ("building_objects.jsonl", "object_bindings.jsonl"):
        path = source / "building-model" / name
        if path.is_file():
            stat = path.stat()
            parts.append(f"{name}:{stat.st_mtime_ns}:{stat.st_size}")
        else:
            parts.append(f"{name}:missing")
    return "|".join(parts)


_ISSUE_KIND_ALIASES = {
    "mark_unbound": frozenset({"mark_unbound", "column_mark_unbound"}),
}


def _issue_kind_aliases(reason_code: str) -> frozenset[str]:
    return _ISSUE_KIND_ALIASES.get(reason_code, frozenset({reason_code}))


def _latest_quality_issues(
    runtime: ProjectRuntime,
    compiler_id: str,
    reason_code: str,
) -> list[Issue]:
    aliases = _issue_kind_aliases(reason_code)
    latest: dict[str, Issue] = {}
    for item in runtime.governance.iter_records():
        if not isinstance(item, Issue):
            continue
        if compiler_id not in item.subject_refs:
            continue
        if item.reason_code not in aliases and item.issue_kind not in aliases:
            continue
        previous = latest.get(item.stable_key)
        if previous is None or item.revision >= previous.revision:
            latest[item.stable_key] = item
    return list(latest.values())


def _issue_payload(resolution: MarkResolution) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    if resolution.rejected_run_mark:
        payload["original_mark"] = resolution.rejected_run_mark
        payload["rejected_run_mark"] = resolution.rejected_run_mark
    if resolution.rejected_reason:
        payload["rejected_reason"] = resolution.rejected_reason
    if resolution.schedule_section is not None:
        payload["schedule_section"] = [
            resolution.schedule_section[0],
            resolution.schedule_section[1],
        ]
    if resolution.segment_section is not None:
        payload["measured_section"] = [
            resolution.segment_section[0],
            resolution.segment_section[1],
        ]
    return payload


def _quality_evidence_refs(
    runtime: ProjectRuntime,
    *record_ids: str,
    mark: str = "",
) -> tuple[str, ...]:
    refs: list[str] = []
    for item in record_ids:
        if item and item not in refs:
            refs.append(item)
    if mark:
        for fact in schedule_row_facts(runtime, mark):
            fact_id = str(fact.record_id or fact.to_record()["record_id"])
            if fact_id not in refs:
                refs.append(fact_id)
    return tuple(refs)


def _supersede_issue(
    runtime: ProjectRuntime,
    previous: Issue,
    *,
    scope: RecordScope,
    description: str,
) -> str:
    record_id = str(previous.record_id or previous.to_record()["record_id"])
    if previous.status is RecordStatus.SUPERSEDED:
        return record_id
    issue = Issue(
        stable_key=previous.stable_key,
        scope=scope,
        issue_kind=previous.issue_kind,
        subject_refs=previous.subject_refs,
        reason_code=previous.reason_code,
        description=description,
        origin=RecordOrigin.CODE,
        evidence_refs=previous.evidence_refs,
        payload=dict(previous.payload or {}),
        status=RecordStatus.SUPERSEDED,
        revision=previous.revision + 1,
        supersedes_refs=(record_id,),
    )
    try:
        runtime.governance.append(issue)
    except Exception:
        return ""
    return str(issue.to_record()["record_id"])


def _record_quality_issue(
    runtime: ProjectRuntime,
    *,
    compiler_id: str,
    revision_ref: str,
    scope: RecordScope,
    reason_code: str,
    description: str,
    evidence_refs: tuple[str, ...] = (),
    payload: dict[str, Any] | None = None,
) -> str:
    canonical_key = stable_id("issue", reason_code, runtime.project_ref, compiler_id)
    existing = _latest_quality_issues(runtime, compiler_id, reason_code)
    for item in existing:
        if item.stable_key == canonical_key:
            continue
        if item.status is RecordStatus.SUPERSEDED:
            continue
        _supersede_issue(
            runtime,
            item,
            scope=scope,
            description=f"superseded by {reason_code} {compiler_id}",
        )
    current = next((item for item in existing if item.stable_key == canonical_key), None)
    payload = dict(payload or {})
    evidence_refs = tuple(item for item in evidence_refs if item)
    if (
        current is not None
        and current.status is RecordStatus.UNRESOLVED
        and current.description == description
        and current.issue_kind == reason_code
        and tuple(current.evidence_refs) == evidence_refs
        and dict(current.payload or {}) == payload
    ):
        return str(current.record_id or current.to_record()["record_id"])
    subject_refs = tuple(item for item in (revision_ref, compiler_id) if item)
    if current is None:
        issue = Issue(
            stable_key=canonical_key,
            scope=scope,
            issue_kind=reason_code,
            subject_refs=subject_refs,
            reason_code=reason_code,
            description=description,
            origin=RecordOrigin.CODE,
            evidence_refs=evidence_refs,
            payload=payload,
        )
    else:
        current_id = str(current.record_id or current.to_record()["record_id"])
        issue = Issue(
            stable_key=canonical_key,
            scope=scope,
            issue_kind=reason_code,
            subject_refs=subject_refs,
            reason_code=reason_code,
            description=description,
            origin=RecordOrigin.CODE,
            evidence_refs=evidence_refs,
            payload=payload,
            revision=current.revision + 1,
            supersedes_refs=(current_id,),
        )
    try:
        runtime.governance.append(issue)
    except Exception:
        return ""
    return str(issue.to_record()["record_id"])


def _supersede_stale_import_failures(
    runtime: ProjectRuntime,
    *,
    description: str,
) -> None:
    latest: dict[str, Issue] = {}
    for item in runtime.governance.iter_records():
        if not isinstance(item, Issue):
            continue
        if item.issue_kind != "building_model_import_failed":
            continue
        previous = latest.get(item.stable_key)
        if previous is None or item.revision >= previous.revision:
            latest[item.stable_key] = item
    scope = RecordScope(project_ref=runtime.project_ref)
    for item in latest.values():
        if item.status is RecordStatus.SUPERSEDED:
            continue
        _supersede_issue(runtime, item, scope=scope, description=description)


def import_building_model(
    runtime: ProjectRuntime,
    source_dir: str | Path,
    *,
    revise_existing: bool = False,
) -> BuildingModelImportReport:
    source = Path(source_dir)
    report = BuildingModelImportReport(project_ref=runtime.project_ref, source_dir=str(source))
    objects = _read_jsonl(source / "building-model" / "building_objects.jsonl")
    bindings_by_object = _binding_index(
        _read_jsonl(source / "building-model" / "object_bindings.jsonl")
    )
    report.total = len(objects)
    if not objects:
        return report

    hashes = _schema_hashes()
    scope = RecordScope(
        project_ref=runtime.project_ref,
        discipline=_discipline(runtime.project_ref, objects),
    )
    capability, _ = runtime.capability_registry().resolve("workspace.compose", "1.0.0")
    existing_objects = _existing_stable_keys(runtime)
    existing_facts = _ground_by_key(runtime)
    handle_index = build_instance_handle_index(objects)
    by_id = {str(item.get("object_id") or ""): item for item in objects}
    pending_facts: list[GroundFact] = []
    prepared: list[tuple[dict[str, Any], str, GroundFact, GroundFact, dict[str, Any], str, list[GroundFact], MarkResolution, bool]] = []

    for obj in objects:
        compiler_id = str(obj.get("object_id") or "")
        compiler_type = str(obj.get("object_type") or "")
        mapped = map_compiler_type(compiler_type)
        if not mapped or not compiler_id:
            report.skipped += 1
            report.objects.append(
                ImportObjectResult(
                    compiler_object_id=compiler_id,
                    compiler_object_type=compiler_type,
                    mapped_type=mapped or "",
                    decision="skipped",
                    error="unmapped or missing object_id",
                )
            )
            continue
        key = stable_key_for(mapped, compiler_id)
        if key in existing_objects and not revise_existing:
            report.skipped += 1
            report.objects.append(
                ImportObjectResult(
                    compiler_object_id=compiler_id,
                    compiler_object_type=compiler_type,
                    mapped_type=mapped,
                    decision="skipped",
                    error="already committed",
                )
            )
            continue
        bindings = bindings_by_object.get(compiler_id, [])
        resolution = resolve_import_mark(obj, by_id, runtime)
        mark = resolution.mark
        handles = handle_index.get(compiler_id, [])
        geom, text, _changed = _make_facts(
            obj=obj,
            mapped_type=mapped,
            bindings=bindings,
            scope=scope,
            existing=existing_facts,
            handles=handles,
            mark=mark,
            by_id=by_id,
            resolution=resolution,
        )
        prev_geom = existing_facts.get(geom.stable_key)
        prev_text = existing_facts.get(text.stable_key)
        if prev_geom is None or prev_geom.revision != geom.revision:
            pending_facts.append(geom)
            existing_facts[geom.stable_key] = geom
        if prev_text is None or prev_text.revision != text.revision:
            pending_facts.append(text)
            existing_facts[text.stable_key] = text
        existing_props = _latest_object_properties(runtime, key)
        asserted = enrich_compiler_properties(
            obj,
            mapped,
            _asserted_properties(
                mapped_type=mapped,
                compiler_id=compiler_id,
                profile=_profile_with_inherit(obj, by_id),
                mark=mark,
            ),
            by_id,
        )
        extra_facts = overlay_ground_properties(runtime, mapped, mark, asserted)
        for name in ("compiler_object_id", "semantic_type", "width_mm", "depth_mm", "height_mm"):
            if name in existing_props:
                asserted[name] = existing_props[name]
        existing_mark = existing_props.get("mark")
        chain_tail = _latest_mark_property(runtime, key)
        heal_chain = _mark_chain_needs_heal(existing_mark, mark, chain_tail)
        retract = bool(
            (
                resolution.rejected_run_mark
                and existing_mark
                and str(existing_mark) == resolution.rejected_run_mark
            )
            or heal_chain
        )
        if existing_mark and not retract:
            asserted["mark"] = existing_mark
        elif mark:
            asserted["mark"] = mark
        else:
            asserted.pop("mark", None)
        prepared.append((obj, mapped, geom, text, asserted, mark, extra_facts, resolution, retract))

    if pending_facts:
        persisted = runtime.ground.append_many(pending_facts)
        restored = {item["stable_key"]: GroundFact.from_record(item) for item in persisted}
        existing_facts.update(restored)

    for obj, mapped, geom_seed, text_seed, asserted, mark, extra_facts, resolution, retract in prepared:
        compiler_id = str(obj.get("object_id") or "")
        compiler_type = str(obj.get("object_type") or "")
        geom = existing_facts[geom_seed.stable_key]
        text = existing_facts[text_seed.stable_key]
        geom_ref = str(geom.to_record()["record_id"])
        text_ref = str(text.to_record()["record_id"])
        extra_refs = tuple(str(item.to_record()["record_id"]) for item in extra_facts)
        evidence = (geom_ref, text_ref, *extra_refs)
        properties = [
            PropertyAssertion(name, value, evidence)
            for name, value in asserted.items()
        ]
        if retract:
            properties.append(
                PropertyAssertion("mark", "", evidence, value_state="retracted")
            )
        properties = tuple(properties)
        object_key = stable_key_for(mapped, compiler_id)
        existing_latest = _latest_object_revision(runtime, object_key)
        existing_live = _latest_object_properties(runtime, object_key)
        skip_commit = bool(
            existing_latest is not None
            and not retract
            and _asserted_matches_existing(existing_live, asserted)
            and _object_geometry_fact_refs(runtime, existing_latest) == {geom_ref}
        )
        if skip_commit:
            decision = "accepted"
            revision_ref = str(
                existing_latest.record_id or existing_latest.to_record()["record_id"]
            )
            issue_refs: list[str] = []
        else:
            assembly = ObjectAssemblySpec(
                object_type=mapped,
                geometry_fact_refs=(geom_ref,),
                document_fact_refs=(),
                properties=properties,
                relation_candidates=(),
                unresolved_slots=(),
                assembly_rationale=(
                    "compiler building-model object imported with instance CAD handles, "
                    "bbox, and optional schedule mark evidence"
                ),
            )
            policy = runtime.validation.policy_registry.resolve(mapped)
            action = GroundedAction(
                action_id=stable_id("action", "building-model-import", QUALITY_STAMP, compiler_id),
                goal=f"import compiler {compiler_type} {compiler_id}",
                capability_id=capability.capability_id,
                capability_version=capability.version,
                parameters=assembly.to_dict(),
                scope=scope,
                allowed_fact_refs=evidence,
                allowed_object_types=(mapped,),
                allowed_properties=policy.properties,
                required_validators=VALIDATION_ORDER,
                skill_ref="building-model.import",
                skill_content_hash=canonical_hash({"skill": "building-model.import"}),
                context_snapshot_hash=canonical_hash({"facts": list(evidence), "quality": QUALITY_STAMP}),
                schema_content_hashes=hashes,
                model_version_hash=canonical_hash({"provider": _PRODUCER, "version": _PRODUCER_VERSION}),
            )
            try:
                execution = runtime.execute_assembly(
                    stable_key=object_key,
                    scope=scope,
                    origin=RecordOrigin.CODE,
                    capability=capability,
                    action=action,
                    assembly=assembly,
                    ground_records=(geom, text, *extra_facts),
                    record_events=False,
                )
            except Exception as exc:  # noqa: BLE001 — keep importing remaining objects
                report.rejected += 1
                report.objects.append(
                    ImportObjectResult(
                        compiler_object_id=compiler_id,
                        compiler_object_type=compiler_type,
                        mapped_type=mapped,
                        decision="error",
                        error=str(exc),
                    )
                )
                continue
            decision = str(execution.commit.outcome)
            revision_ref = str(execution.commit.canonical_ref or "")
            issue_refs = list(execution.commit.issue_refs)
        quality_gaps: list[tuple[str, str]] = []
        if retract:
            quality_gaps.append((
                "mark_inheritance_retracted",
                (
                    f"retracted inherited mark {resolution.rejected_run_mark}: "
                    f"{resolution.rejected_reason} "
                    f"(segment {_section_label(resolution.segment_section)} vs "
                    f"schedule {_section_label(resolution.schedule_section)})"
                ),
            ))
        elif mapped in _MARK_REQUIRED and not asserted.get("mark"):
            if resolution.rejected_run_mark:
                quality_gaps.append((
                    "mark_unbound",
                    (
                        f"rejected inherited mark {resolution.rejected_run_mark}: "
                        f"{resolution.rejected_reason} "
                        f"(segment {_section_label(resolution.segment_section)} vs "
                        f"schedule {_section_label(resolution.schedule_section)})"
                    ),
                ))
            else:
                quality_gaps.append((
                    "mark_unbound",
                    f"{mapped} {compiler_id} has no bindable mark",
                ))
        if mapped in _SECTION_TYPES and ("width_mm" not in asserted or "depth_mm" not in asserted):
            quality_gaps.append((
                "section_unbound",
                f"{mapped} {compiler_id} missing width_mm/depth_mm",
            ))
        if mapped == "wall" and "width_mm" not in asserted:
            quality_gaps.append((
                "section_unbound",
                f"wall {compiler_id} missing thickness/width_mm",
            ))
        if mapped == "slab" and "depth_mm" not in asserted:
            quality_gaps.append((
                "section_unbound",
                f"slab {compiler_id} missing thickness/depth_mm",
            ))
        if mapped in _OPENING_TYPES and ("width_mm" not in asserted or "height_mm" not in asserted):
            quality_gaps.append((
                "opening_size_unbound",
                f"{mapped} {compiler_id} missing width_mm/height_mm",
            ))
        open_kinds = {reason_code for reason_code, _ in quality_gaps}
        mark_for_evidence = resolution.rejected_run_mark or mark
        issue_evidence = _quality_evidence_refs(
            runtime, geom_ref, text_ref, *extra_refs, mark=mark_for_evidence
        )
        issue_payload = _issue_payload(resolution)
        for reason_code, description in quality_gaps:
            extra_payload = (
                issue_payload
                if reason_code in {"mark_inheritance_retracted", "mark_unbound"}
                and issue_payload
                else {}
            )
            extra_evidence = (
                issue_evidence
                if reason_code in {"mark_inheritance_retracted", "mark_unbound"}
                else (geom_ref, text_ref)
            )
            issue_ref = _record_quality_issue(
                runtime,
                compiler_id=compiler_id,
                revision_ref=revision_ref,
                scope=scope,
                reason_code=reason_code,
                description=description,
                evidence_refs=extra_evidence,
                payload=extra_payload,
            )
            if issue_ref:
                issue_refs.append(issue_ref)
        for stale in (
            "mark_unbound",
            "mark_inheritance_retracted",
            "section_unbound",
            "opening_size_unbound",
        ):
            if stale in open_kinds:
                continue
            for item in _latest_quality_issues(runtime, compiler_id, stale):
                if item.status is RecordStatus.SUPERSEDED:
                    continue
                closed = _supersede_issue(
                    runtime,
                    item,
                    scope=scope,
                    description=f"resolved: {stale} no longer applies to {compiler_id}",
                )
                if closed:
                    issue_refs.append(closed)
        if decision == "accepted":
            report.accepted += 1
        else:
            report.rejected += 1
        done = report.accepted + report.rejected + report.skipped
        if done == 1 or done % 25 == 0 or done == report.total:
            print(
                f"building-model import {runtime.project_ref}: "
                f"{done}/{report.total} accepted={report.accepted} "
                f"rejected={report.rejected} skipped={report.skipped}",
                file=sys.stderr,
                flush=True,
            )
        report.objects.append(
            ImportObjectResult(
                compiler_object_id=compiler_id,
                compiler_object_type=compiler_type,
                mapped_type=mapped,
                decision=decision,
                object_revision_ref=revision_ref,
                issue_refs=issue_refs,
            )
        )
    if report.rejected == 0:
        _supersede_stale_import_failures(
            runtime,
            description=(
                f"superseded: later import completed without rejection "
                f"(accepted={report.accepted} skipped={report.skipped} total={report.total})"
            ),
        )
    return report
