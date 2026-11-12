"""审查证据引用结构构件（WP-H）：display_bbox、occurrences、object_refs。

Ground 事实按 docs/column-slab-extractors-design.md 第 3 节的形状合成；坐标取自
official-structure 的真实图框量级。全部用临时目录，不碰真实 .runtime / outputs。

运行::
    python -m unittest tests.test_review_evidence_components -v
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import queue
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from docx import Document

from cdm_ir.capabilities import catalog
from cdm_ir.capabilities.envelope import host_rendered_bytes
from cdm_ir.capabilities.paging import INLINE_BUDGET
from cdm_ir.capabilities.review_findings_tools import (
    MAX_OBJECT_REFS_PER_EVIDENCE,
    RECOVERY_HINT,
    REVIEW_FINDINGS_RECORD_INPUT,
    UNRESOLVED_REFS_MAX,
    UNRESOLVED_REFS_PER_CALL,
    finding_card,
    findings_executors,
    make_findings_record_executor,
)
from cdm_ir.capabilities.ui_reveal_findings import make_reveal_findings_executor
from cdm_ir.kernel import RecordScope
from cdm_ir.ledger.models import GeometryBinding
from cdm_ir.plan.inbox import InboxDocument, MemoryPlanInbox
from cdm_ir.review.evidence_boxes import (
    DRAWING_SIDE_WRITERS,
    MAX_BOXES_PER_EVIDENCE,
    MAX_REF_CHARS,
    approved_drawing_writers,
    box_list,
    box_too_large,
    clamp_box,
    cluster_boxes,
    coerce_box,
    component_label,
    drawing_catalog,
    handle_drawings,
    object_geometry_refs,
    resolve_evidence_boxes,
    resolve_fact_boxes,
    resolve_handle_boxes,
)
from cdm_ir.review.findings_store import (
    ReviewFindingsStore,
    component_labels,
    evidence_components,
    finding_http_row,
    finding_id_for,
)
from cdm_ir.views.service import ViewNotFound
from cdm_ir.vnext.desktop_bridge.display import DisplayHub

PROJECT_ID = "demo"
PROJECT_REF = "project:demo"
ENTRY_ID = "inbox:reference:0123456789abcdef"
SESSION_REF = "desktop:s1"
RECORD_ID = "review.findings.record"

SHEETS = {
    "6DC25": ("5/33", "基础平面图", [43210.55, 148917.83, 44399.55, 149758.83]),
    "6D8D4": ("6/33", "水池处筏板基础底板配筋图", [44518.22, 148906.85, 45707.22, 149747.85]),
    "57C41": ("8/33", "基础顶面至标高7.750m柱平面定位图",
              [37976.133247, 147883.759698, 39165.133247, 148724.759698]),
    "239FD": ("19/33", "标高7.750m处现浇板配筋图",
              [40670.841561, 144625.657041, 41859.841561, 145466.657041]),
}
RAFT_ON_6DC25 = [43499.46, 149229.12, 44023.46, 149508.12]
RAFT_ON_6D8D4 = [44612.19, 149381.33, 45136.19, 149660.33]
BPB01_MARK = [43551.7, 149527.4, 43573.4, 149530.4]
KZ1_OUTLINE = [38072.30261380106, 148078.10016161593, 38079.30261380153, 148085.10016161407]
PANEL_BBOX = [41628.2, 144921.0, 41645.7, 144944.5]
PANEL_H_TEXT = [41628.11217566639, 144932.9998532974, 41634.412175666395, 144935.9998532974]
BEAM_LINES = {"5E7B3": [41200.0, 145000.0, 41200.0, 145031.0], "5EA4B": [41204.3, 145000.0, 41204.3, 145031.0]}
BUILDING_LOCAL_BBOX = [548.108, -468.293, 748.108, 41.72]


def fact_ref(kind: str, digit: str) -> str:
    return f"ground.{kind}:" + digit * 32 + "@1"


FACT_BPB01 = fact_ref("slab-instance", "a")
FACT_KZ1 = fact_ref("column-instance", "b")
FACT_PANEL = fact_ref("slab-panel", "c")
FACT_PANEL_EDGE = fact_ref("slab-panel", "d")
FACT_PANEL_OUTSIDE = fact_ref("slab-panel", "e")
FACT_PANEL_PLAIN = fact_ref("slab-panel", "f")
FACT_BEAM_SHEET_FREE = "ground:building-model:geometry:beam-instance:" + "1" * 24 + "@1"
FACT_BEAM_BARE = "ground:building-model:geometry:beam-instance:" + "2" * 24 + "@1"
FACT_MISSING = fact_ref("column-instance", "9")
LEGACY_HANDLE = "ground.structure-extraction-candidate:" + "3" * 32 + "@1"
LEGACY_BBOX = "ground.structure-extraction-candidate:" + "4" * 32 + "@1"
LEGACY_OUTSIDE = "ground.structure-extraction-candidate:" + "5" * 32 + "@1"
LEGACY_OTHER = "ground.structure-extraction-candidate:" + "6" * 32 + "@1"
LEGACY_EDGE = "ground.structure-extraction-candidate:" + "7" * 32 + "@1"
LEGACY_NO_DRAWING = "ground.structure-extraction-candidate:" + "8" * 32 + "@1"

OBJ_KZ1 = "canonical:column:kz1"
OBJ_BPB01 = "canonical:slab:bpb01"
OBJ_BEAM = "canonical:beam:beam-sheet-free"
OBJ_BEAM_BARE = "canonical:beam:beam-bare"
OBJ_LOST = "canonical:column:lost-geometry"
OBJ_UNBOUND = "canonical:slab:unbound"
OBJ_FOREIGN = "canonical:column:foreign-binding"


def rounded(box) -> list[float]:
    return [round(float(value), 4) for value in box]


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8",
    )


def rect_lines(handles: list[str], box: list[float]) -> list[dict]:
    x0, y0, x1, y1 = box
    sides = [[x0, y0, x1, y0], [x1, y0, x1, y1], [x0, y1, x1, y1], [x0, y0, x0, y1]]
    return [{"handle": handle, "bbox": side} for handle, side in zip(handles, sides)]


ENTITIES = {
    "6DC25": [
        *rect_lines(["80B46", "80B47", "80B48", "80B49"], RAFT_ON_6DC25),
        {"handle": "6EE95", "bbox": BPB01_MARK},
        {"handle": "6EE94", "bbox": [43548.0, 149508.12, 43551.7, 149527.4]},
        {"handle": "80C08", "bbox": [43600.0, 149300.0, 43660.0, 149303.0]},
    ],
    "6D8D4": [
        *rect_lines(["81432", "81433", "81434", "81435"], RAFT_ON_6D8D4),
        {"handle": "6B8DC", "bbox": [44600.0, 149100.0, 44700.0, 149104.0]},
    ],
    "57C41": [
        {"handle": "4B496", "bbox": KZ1_OUTLINE},
        {"handle": "4B4F0", "bbox": [38080.30261380246, 148085.2501616163, 38085.34261380246, 148088.2501616163]},
    ],
    "239FD": [
        {"handle": "6B9D", "bbox": PANEL_H_TEXT},
        {"handle": "247C1", "bbox": [40939.79433753944, 144739.85892163275, 41070.01012869944, 144745.70868763275]},
        *({"handle": handle, "bbox": box} for handle, box in BEAM_LINES.items()),
    ],
}


def build_outputs(root: Path) -> Path:
    """Compiler outputs with four sheets: presenter-view boxes plus title-block numbers."""

    outputs = root / "outputs" / PROJECT_ID
    (outputs / "sheet-packages").mkdir(parents=True)
    write_jsonl(outputs / "documents" / "sheet_contexts.jsonl", [
        {"drawing_number": drawing, "title_block_drawing_number": number, "original_title": title}
        for drawing, (number, title, _frame) in SHEETS.items()
    ])
    view = outputs / "presenter-view"
    (view / "sheets").mkdir(parents=True)
    (view / "manifest.json").write_text(json.dumps({
        "sheets": [{"drawing_number": drawing} for drawing in SHEETS],
    }), encoding="utf-8")
    for drawing, (_number, _title, frame) in SHEETS.items():
        sheet = view / "sheets" / drawing
        sheet.mkdir()
        (sheet / "index.json").write_text(json.dumps({"frame_bbox": frame}), encoding="utf-8")
        write_jsonl(sheet / "entities.jsonl", ENTITIES[drawing])
    return outputs


PRODUCERS = {
    "slab_instance": "extract.slab_extractor",
    "slab_panel": "extract.slab_extractor",
    "column_instance": "extract.column_extractor",
    "schedule_row": "extract.column_extractor",
    "cad_geometry_profile": "building-model-importer",
    "axis_source": "extract.axis_grid",
    "axis_member": "extract.axis_grid",
    "axis_grid": "extract.axis_grid",
    "annotation_group": "extract.annotation_object_end",
    "pingfa_mark": "extract.pingfa_beam_mark",
    "index_link": "extract.section_index_reconcile",
}
COLUMN_SLAB_WRITERS = frozenset({"extract.column_extractor", "extract.slab_extractor"})


def ground_fact(
    record_id: str, kind: str, drawing: str | None, value: dict, *, revision: int = 1,
) -> dict:
    scope = {"project_ref": PROJECT_REF, "discipline": "structure"}
    if drawing:
        scope["drawing_ref"] = f"drawing:{drawing}"
    return {
        "record_id": record_id,
        "stable_key": record_id.rsplit("@", 1)[0],
        "revision": revision,
        "record_type": "GroundFact",
        "origin": "deterministic",
        "producer": PRODUCERS.get(kind, "extract.structure_specialist_ground"),
        "fact_kind": kind,
        "scope": scope,
        "value": value,
    }


def source(drawing: str, handle: str | None, bbox, **extra) -> dict:
    return {"drawing_number": drawing, "drawing_title": SHEETS[drawing][1], "handle": handle, "bbox": bbox, **extra}


def bpb01_fact(*, display_bbox=RAFT_ON_6DC25, occurrence_bboxes: bool = True) -> dict:
    """``slab_instance`` BPB01 (design §3.4): source on 05/33, outline on 05/33 and 06/33."""

    occurrences = [
        {"drawing_id": "6DC25", "outline_handles": ["80B46", "80B47", "80B48", "80B49"],
         "leader": "6EE94", "bbox": RAFT_ON_6DC25},
        {"drawing_id": "6D8D4", "outline_handles": ["81432", "81433", "81434", "81435"],
         "bbox": RAFT_ON_6D8D4, "matched_by": "same_axis_relative_outline"},
    ]
    if not occurrence_bboxes:
        for item in occurrences:
            del item["bbox"]
    extra = {"display_bbox": display_bbox} if display_bbox is not None else {}
    return ground_fact(FACT_BPB01, "slab_instance", "6DC25", {
        "mark": "BPB01", "mark_key": "BPB01", "slab_kind": "raft",
        "thickness_mm": {"value": 600, "raw": "BPB01 h=600", "handles": ["6EE95"], "basis": "mark_text"},
        "occurrences": occurrences,
        "size_mm": [52400, 27900],
        "source": source("6DC25", "6EE95", BPB01_MARK, **extra),
    })


def column_fact() -> dict:
    """``column_instance`` KZ-1 on 08/33 (design §3.3): no display_bbox, outline handle."""

    return ground_fact(FACT_KZ1, "column_instance", "57C41", {
        "drawing_id": "57C41", "formal_number": "08/33", "view_key": "primary",
        "mark": {"value": "KZ-1", "mark_key": "KZ1", "state": "bound_adjacent", "handles": ["4B4F0"]},
        "outline": {"kind": "rect", "handles": ["4B496"], "bbox": rounded(KZ1_OUTLINE)},
        "section_mm": {"b": 700, "h": 700, "basis": "outline_times_unit_factor"},
        "handles": ["4B496", "4B4F0"],
        "confidence_class": "high",
        "source": source("57C41", "4B496", [38072.3, 148078.1, 38079.3, 148085.1]),
    })


def panel_fact(record_id: str, *, display_bbox=PANEL_BBOX) -> dict:
    """``slab_panel`` on 19/33 (design §3.4): handle = the h= text, bbox = the panel."""

    extra = {"display_bbox": display_bbox} if display_bbox is not None else {}
    return ground_fact(record_id, "slab_panel", "239FD", {
        "drawing_id": "239FD", "view_key": "primary",
        "classification": {"value": "slab", "cues": ["local_h_text"]},
        "geometry": {"bbox": PANEL_BBOX, "is_rect": True, "basis": "beam_line_face_decomposition"},
        "thickness_mm": {"value": 120, "raw": "h=120", "handles": ["6B9D"], "basis": "local_text"},
        "handles": ["6B9D"],
        "source": source("239FD", "6B9D", PANEL_BBOX, **extra),
    })


def building_geometry_fact(record_id: str, handles: list[str]) -> dict:
    """Building-model ``cad_geometry_profile``: no drawing, bbox in building-local mm."""

    return ground_fact(record_id, "cad_geometry_profile", None, {
        "handles": handles,
        "cad_entities": [f"cad:{handle}" for handle in handles],
        "bbox": BUILDING_LOCAL_BBOX,
        "coordinate_system": "wcs",
        "unit": "mm",
        "compiler_object_type": "BeamInstance",
    })


def legacy_candidate(record_id: str, drawing: str | None, handle: str | None, bbox) -> dict:
    """Pre-WP-H Ground candidate shape: bare ``scope.drawing_ref``, ``value.candidate.source``."""

    scope = {"project_ref": PROJECT_REF}
    if drawing:
        scope["drawing_ref"] = drawing
    payload_source = {"handle": handle, "bbox": bbox}
    if drawing:
        payload_source.update(drawing_number=drawing, drawing_title=SHEETS[drawing][1])
    return {
        "record_id": record_id,
        "stable_key": record_id.rsplit("@", 1)[0],
        "revision": 1,
        "record_type": "GroundFact",
        "origin": "deterministic",
        "producer": "extract.structure_specialist_ground",
        "fact_kind": "structure_extraction_candidate",
        "scope": scope,
        "value": {"candidate": {"property": "material.concrete.grade", "source": payload_source}},
    }


def ground_records() -> list[dict]:
    return [
        bpb01_fact(),
        column_fact(),
        panel_fact(FACT_PANEL),
        panel_fact(FACT_PANEL_EDGE, display_bbox=[41800.0, 144900.0, 41900.0, 144950.0]),
        panel_fact(FACT_PANEL_OUTSIDE, display_bbox=[50000.0, 50000.0, 50010.0, 50010.0]),
        panel_fact(FACT_PANEL_PLAIN, display_bbox=None),
        building_geometry_fact(FACT_BEAM_SHEET_FREE, ["5E7B3", "5EA4B"]),
        building_geometry_fact(FACT_BEAM_BARE, []),
        legacy_candidate(LEGACY_HANDLE, "6D8D4", "6B8DC", [44600.0, 149100.0, 44700.0, 149104.0]),
        legacy_candidate(LEGACY_BBOX, "6D8D4", "6B8DE", [44800.0, 149200.0, 44900.0, 149210.0]),
        legacy_candidate(LEGACY_OUTSIDE, "6D8D4", None, [8000.0, 8000.0, 8100.0, 8010.0]),
        legacy_candidate(LEGACY_OTHER, "6DC25", "80C08", [43600.0, 149300.0, 43660.0, 149303.0]),
        legacy_candidate(LEGACY_EDGE, "6D8D4", None, [45700.0, 149700.0, 45800.0, 149800.0]),
        legacy_candidate(LEGACY_NO_DRAWING, None, "6B8DC", [44600.0, 149100.0, 44700.0, 149104.0]),
    ]


class FakeGroundIndex:
    def __init__(self, records: list[dict]) -> None:
        self.records = {row["record_id"]: row for row in records}

    def get(self, record_id: str):
        row = self.records.get(record_id)
        return json.loads(json.dumps(row)) if row is not None else None

    def get_many(self, record_ids):
        return [self.get(item) for item in record_ids]

    def query(self, *, fact_kinds=(), project_ref=None, limit=100, **_ignored):
        rows = [
            self.get(key) for key, row in self.records.items()
            if row["fact_kind"] in fact_kinds
            and (project_ref is None or row["scope"].get("project_ref") == project_ref)
        ]
        return rows[:limit]


def geometry_binding(record_id: str, subject: str, facts: list[str]) -> GeometryBinding:
    return GeometryBinding(
        stable_key=record_id.rsplit("@", 1)[0],
        scope=RecordScope(project_ref=PROJECT_REF),
        subject_ref=subject,
        geometry_fact_refs=tuple(facts),
        coordinate_system_ref="coordinate-system:test",
        validator_refs=("validator:test",),
        record_id=record_id,
    )


class FakeViews:
    """``ViewService`` stand-in: ``get_object`` plus ``ledger_store.iter_records``."""

    def __init__(self, objects: dict[str, list[str]], bindings: list[GeometryBinding], *, broken: bool = False):
        self.objects = objects
        self.ledger_store = SimpleNamespace(iter_records=lambda: iter(bindings))
        self.broken = broken

    def get_object(self, stable_key: str):
        if self.broken:
            raise RuntimeError("ledger offline")
        if stable_key not in self.objects:
            raise ViewNotFound(stable_key)
        return SimpleNamespace(stable_key=stable_key, geometry_binding_refs=tuple(self.objects[stable_key]))


def fake_views(**kwargs) -> FakeViews:
    bindings = [
        geometry_binding("geometry-binding:kz1@1", OBJ_KZ1, [FACT_KZ1]),
        geometry_binding("geometry-binding:bpb01@1", OBJ_BPB01, [FACT_BPB01]),
        geometry_binding("geometry-binding:beam@1", OBJ_BEAM, [FACT_BEAM_SHEET_FREE]),
        geometry_binding("geometry-binding:beam-bare@1", OBJ_BEAM_BARE, [FACT_BEAM_BARE]),
        geometry_binding("geometry-binding:lost@1", OBJ_LOST, [FACT_MISSING]),
        geometry_binding("geometry-binding:foreign@1", OBJ_KZ1, [FACT_KZ1]),
    ]
    objects = {
        OBJ_KZ1: ["geometry-binding:kz1@1"],
        OBJ_BPB01: ["geometry-binding:bpb01@1"],
        OBJ_BEAM: ["geometry-binding:beam@1"],
        OBJ_BEAM_BARE: ["geometry-binding:beam-bare@1"],
        OBJ_LOST: ["geometry-binding:lost@1"],
        OBJ_UNBOUND: [],
        OBJ_FOREIGN: ["geometry-binding:foreign@1"],
    }
    return FakeViews(objects, bindings, **kwargs)


def build_plan_docx() -> bytes:
    document = Document()
    document.add_heading("混凝土工程施工方案", 0)
    document.add_heading("3 混凝土施工", 1)
    document.add_paragraph("基础筏板BPB01属大体积混凝土，筏板混凝土强度等级C35，厚度600mm。")
    document.add_paragraph("框架柱KZ-1截面700×700，混凝土强度等级C40。")
    document.add_paragraph("标高7.750m处现浇板厚120mm，梁板同时浇筑。")
    document.add_paragraph("养护时间不少于7天。")
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def inbox_document(data: bytes) -> InboxDocument:
    return InboxDocument(
        entry_id=ENTRY_ID,
        stored_name="file.docx",
        title="混凝土工程施工方案",
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        sha256=hashlib.sha256(data).hexdigest(),
        bytes=len(data),
        original_name="混凝土工程施工方案.docx",
        suffix=".docx",
        data=data,
        received_at="2026-11-10T00:00:00+00:00",
    )


def tool_context() -> SimpleNamespace:
    return SimpleNamespace(
        scope=RecordScope(project_ref=PROJECT_REF), index=None, session_ref=SESSION_REF, action=None,
    )


def finding(evidence: list[dict], **overrides) -> dict:
    row = {
        "title": "筏板 BPB01 厚度与图纸核对",
        "severity": "medium",
        "category": "needs_confirmation",
        "reason": "图纸 05/33《基础平面图》标 BPB01 h=600。",
        "plan_anchor": {"quote": "基础筏板BPB01属大体积混凝土"},
        "evidence": evidence,
    }
    row.update(overrides)
    return row


def legacy_fact_boxes(index, refs):
    """``resolve_fact_boxes`` before WP-H, copied for the regression comparison."""

    found = {}
    for ref, record in zip(refs, index.get_many(refs)):
        if not isinstance(record, dict):
            continue
        value = record.get("value") or {}
        candidate = value.get("candidate") if isinstance(value.get("candidate"), dict) else value
        payload_source = candidate.get("source") if isinstance(candidate.get("source"), dict) else {}
        drawing = str((record.get("scope") or {}).get("drawing_ref") or "").removeprefix("drawing:") or str(
            payload_source.get("drawing_number") or ""
        ).strip()
        if not drawing:
            continue
        handle = str(payload_source.get("handle") or "").strip().upper()
        found[ref] = {"drawing_id": drawing, "handle": handle, "box": coerce_box(payload_source.get("bbox"))}
    return found


def legacy_item(outputs, drawing_id, handles, fact_refs, index):
    """The per-item loop of ``_resolve_evidence`` before WP-H, copied for the regression comparison."""

    resolution = resolve_handle_boxes(outputs, drawing_id, handles)
    frame = resolution.frame_bbox
    boxes = dict(resolution.boxes)
    kept_handles = list(boxes)
    unresolved = list(resolution.unresolved)
    fact_boxes, kept_facts = [], []
    located = legacy_fact_boxes(index, fact_refs)
    for ref in fact_refs:
        fact = located.get(ref)
        if fact is None or fact["drawing_id"].upper() != drawing_id.upper():
            unresolved.append(ref)
            continue
        handle = fact["handle"]
        if handle and handle not in boxes:
            found = resolve_handle_boxes(outputs, drawing_id, [handle]).boxes
            if handle in found:
                boxes[handle] = found[handle]
                kept_handles.append(handle)
        if handle and handle in boxes:
            kept_facts.append(ref)
            continue
        inside = clamp_box(fact["box"], frame) if fact["box"] is not None else None
        if inside is None:
            unresolved.append(ref)
            continue
        fact_boxes.append(inside)
        kept_facts.append(ref)
    rows = [box_list(boxes[handle]) for handle in kept_handles] + [box_list(box) for box in fact_boxes]
    return kept_handles, kept_facts, rows, list(dict.fromkeys(unresolved))


class ComponentFixture(unittest.TestCase):
    """Temp compiler outputs with four sheets, one plan, synthetic Ground facts and a findings store."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="cdm-ir-evidence-components-")
        self.root = Path(self._tmp.name)
        self.outputs = build_outputs(self.root)
        self.index = FakeGroundIndex(ground_records())
        self.inbox = MemoryPlanInbox([inbox_document(build_plan_docx())])
        self.store = ReviewFindingsStore(
            self.root / "project" / "review" / "findings.jsonl", project_ref=PROJECT_REF,
        )
        self.record = self.make_record()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def make_record(self, view_service=None, index=None):
        return make_findings_record_executor(
            findings_store=self.store,
            plan_inbox=self.inbox,
            compiler_outputs_dir=self.outputs,
            bound_index=index or self.index,
            view_service=view_service,
        )

    def resolve(self, drawing_id: str, **refs):
        return resolve_evidence_boxes(self.outputs, drawing_id, index=self.index, **refs)

    def record_findings(self, *findings: dict, record=None) -> dict:
        return (record or self.record)({"inbox_entry_id": ENTRY_ID, "findings": list(findings)}, tool_context())

    def record_ok(self, *findings: dict, record=None) -> dict:
        result = self.record_findings(*findings, record=record)
        self.assertEqual(result["status"], "ok", result)
        return result

    def stored_evidence(self, result: dict, position: int = 0) -> list[dict]:
        return self.store.get(result["data"]["recorded"][position]["finding_id"])["evidence"]


class DisplayBoxAndOccurrenceTests(ComponentFixture):
    def test_bpb01_outline_on_both_drawings(self) -> None:
        result = self.record_ok(finding([
            {"drawing_id": "05/33", "fact_refs": [FACT_BPB01], "note": "BPB01 h=600"},
            {"drawing_id": "06/33", "fact_refs": [FACT_BPB01]},
        ]))
        recorded = result["data"]["recorded"][0]
        self.assertEqual(recorded["drawing_ids"], ["6DC25", "6D8D4"])
        self.assertEqual(recorded["unresolved_refs"], [])
        first, second = self.stored_evidence(result)
        self.assertEqual(first["drawing_id"], "6DC25")
        self.assertEqual(first["boxes"], [RAFT_ON_6DC25])
        self.assertNotIn(BPB01_MARK, first["boxes"])
        self.assertEqual(first["handles"], [])
        self.assertEqual(first["fact_refs"], [FACT_BPB01])
        self.assertEqual(second["drawing_id"], "6D8D4")
        self.assertEqual(second["boxes"], [RAFT_ON_6D8D4])
        self.assertEqual(second["fact_refs"], [FACT_BPB01])
        self.assertFalse(any("未解析" in note for note in result["warnings"]), result["warnings"])

    def test_bpb01_outline_reaches_the_display_command(self) -> None:
        hub = DisplayHub(outputs_dir=self.outputs.parent, cache_root=self.root / "cache", projects_root=self.root)
        commands = hub.bus.subscribe(PROJECT_ID, "client-1")
        reveal = make_reveal_findings_executor(
            hub.port(), findings_store=self.store, compiler_outputs_dir=self.outputs,
        )
        self.record_ok(finding([
            {"drawing_id": "05/33", "fact_refs": [FACT_BPB01]},
            {"drawing_id": "06/33", "fact_refs": [FACT_BPB01]},
        ]))
        for drawing, outline in (("05/33", RAFT_ON_6DC25), ("06/33", RAFT_ON_6D8D4)):
            result = reveal({"drawing_id": drawing}, tool_context())
            self.assertEqual(result["data"]["display_state"], "accepted", result)
            self.assertEqual(commands.get_nowait()["items"][0]["boxes"], [outline], drawing)
        with self.assertRaises(queue.Empty):
            commands.get_nowait()

    def test_occurrence_order_display_then_bbox_then_outline_handles(self) -> None:
        self.index.records[FACT_BPB01] = bpb01_fact(display_bbox=None)
        self.assertEqual(
            [box_list(box) for box in self.resolve("6DC25", fact_refs=[FACT_BPB01]).boxes], [RAFT_ON_6DC25],
        )
        self.index.records[FACT_BPB01] = bpb01_fact(occurrence_bboxes=False)
        on_source = self.resolve("6DC25", fact_refs=[FACT_BPB01])
        self.assertEqual([box_list(box) for box in on_source.boxes], [RAFT_ON_6DC25])
        on_second = self.resolve("6D8D4", fact_refs=[FACT_BPB01])
        self.assertEqual([box_list(box) for box in on_second.boxes], [RAFT_ON_6D8D4])
        self.assertEqual(on_second.handles, ())
        self.assertEqual(on_second.fact_refs, (FACT_BPB01,))

    def test_display_bbox_only_applies_on_the_fact_drawing(self) -> None:
        self.index.records[FACT_BPB01] = bpb01_fact(display_bbox=[44700.0, 149400.0, 44800.0, 149500.0])
        found = self.resolve("6D8D4", fact_refs=[FACT_BPB01])
        self.assertEqual([box_list(box) for box in found.boxes], [RAFT_ON_6D8D4])

    def test_column_and_slab_panel_resolve_to_their_own_boxes(self) -> None:
        result = self.record_ok(finding(
            [
                {"drawing_id": "08/33", "fact_refs": [FACT_KZ1]},
                {"drawing_id": "19/33", "fact_refs": [FACT_PANEL]},
            ],
            title="KZ-1 与 7.750 板核对",
            plan_anchor={"quote": "框架柱KZ-1截面700×700"},
        ))
        column, panel = self.stored_evidence(result)
        self.assertEqual(column["drawing_id"], "57C41")
        self.assertEqual(column["handles"], ["4B496"])
        self.assertEqual(column["boxes"], [rounded(KZ1_OUTLINE)])
        self.assertEqual(panel["drawing_id"], "239FD")
        self.assertEqual(panel["handles"], [])
        self.assertEqual(panel["fact_refs"], [FACT_PANEL])
        self.assertEqual(panel["boxes"], [PANEL_BBOX])

    def test_display_bbox_partly_outside_the_frame_is_clamped(self) -> None:
        found = self.resolve("239FD", fact_refs=[FACT_PANEL_EDGE])
        self.assertEqual([box_list(box) for box in found.boxes], [[41800.0, 144900.0, 41859.8416, 144950.0]])
        self.assertEqual(found.unresolved, ())

    def test_display_bbox_entirely_outside_falls_back_to_the_handle(self) -> None:
        found = self.resolve("239FD", fact_refs=[FACT_PANEL_OUTSIDE])
        self.assertEqual(found.handles, ("6B9D",))
        self.assertEqual([box_list(box) for box in found.boxes], [rounded(PANEL_H_TEXT)])

    def test_malformed_display_bbox_is_ignored(self) -> None:
        for bad in ([1.0, 2.0, 3.0], [float("nan"), 0.0, 1.0, 1.0], [True, 0, 1, 1], "41628,144921,41645,144944"):
            record = panel_fact(FACT_PANEL, display_bbox=bad)
            self.index.records[FACT_PANEL] = json.loads(json.dumps(record, allow_nan=True))
            found = self.resolve("239FD", fact_refs=[FACT_PANEL])
            self.assertEqual(found.handles, ("6B9D",), bad)
            self.assertEqual([box_list(box) for box in found.boxes], [rounded(PANEL_H_TEXT)], bad)

    def test_panel_without_display_bbox_keeps_the_text_handle_box(self) -> None:
        found = self.resolve("239FD", fact_refs=[FACT_PANEL_PLAIN])
        self.assertEqual(found.handles, ("6B9D",))
        self.assertEqual([box_list(box) for box in found.boxes], [rounded(PANEL_H_TEXT)])

    def test_same_box_from_two_component_facts_is_drawn_once(self) -> None:
        self.index.records[FACT_PANEL_EDGE] = panel_fact(FACT_PANEL_EDGE)
        found = self.resolve("239FD", fact_refs=[FACT_PANEL, FACT_PANEL_EDGE, FACT_PANEL])
        self.assertEqual(found.fact_refs, (FACT_PANEL, FACT_PANEL_EDGE))
        self.assertEqual([box_list(box) for box in found.boxes], [PANEL_BBOX])


class WrongDrawingTests(ComponentFixture):
    def test_citation_under_a_drawing_without_occurrence_is_dropped_with_reason(self) -> None:
        result = self.record_ok(finding([
            {"drawing_id": "08/33", "fact_refs": [FACT_BPB01]},
            {"drawing_id": "06/33", "fact_refs": [FACT_BPB01]},
        ]))
        recorded = result["data"]["recorded"][0]
        self.assertEqual(recorded["drawing_ids"], ["6D8D4", "6DC25"])
        self.assertEqual(recorded["also_boxed_on"], ["6DC25"])
        self.assertEqual(recorded["unresolved_handles"], [FACT_BPB01])
        self.assertEqual(recorded["unresolved_refs"], [{
            "drawing_id": "57C41", "ref": FACT_BPB01, "reason": "fact_not_on_drawing",
            "drawings": ["6DC25", "6D8D4"],
        }])
        warning = next(note for note in result["warnings"] if "未解析出图框" in note)
        self.assertIn("事实不在该图上 1 个（所在图纸：6DC25、6D8D4）", warning)

    def test_only_wrong_drawing_evidence_rejects_the_finding(self) -> None:
        result = self.record_findings(finding([{"drawing_id": "05/33", "fact_refs": [FACT_KZ1]}]))
        self.assertEqual(result["status"], "error")
        rejected = result["data"]["rejected"][0]
        self.assertEqual(rejected["reason"], "evidence_unresolved")
        self.assertEqual(rejected["unresolved_handles"], [FACT_KZ1])
        self.assertEqual(rejected["unresolved_refs"], [{
            "drawing_id": "6DC25", "ref": FACT_KZ1, "reason": "fact_not_on_drawing", "drawings": ["57C41"],
        }])
        self.assertEqual(rejected["dropped_evidence"], [{"drawing_id": "6DC25", "reason": "no_box_resolved"}])
        self.assertEqual(self.store.latest(), {})

    def test_plan_internal_still_records_without_resolvable_evidence(self) -> None:
        result = self.record_ok(finding(
            [{"drawing_id": "05/33", "fact_refs": [FACT_KZ1]}],
            title="养护时间前后不一致", category="plan_internal", plan_anchor={"quote": "养护时间不少于7天"},
        ))
        recorded = result["data"]["recorded"][0]
        self.assertEqual(recorded["drawing_ids"], [])
        self.assertEqual(recorded["unresolved_refs"][0]["reason"], "fact_not_on_drawing")

    def test_unknown_fact_and_unknown_drawing_reasons(self) -> None:
        result = self.record_ok(finding([
            {"drawing_id": "99/33", "fact_refs": [FACT_BPB01], "handles": ["6EE95"]},
            {"drawing_id": "05/33", "fact_refs": [FACT_MISSING, FACT_BPB01], "handles": ["FFFF"]},
        ]))
        reasons = {row["ref"]: (row["drawing_id"], row["reason"]) for row in result["data"]["recorded"][0]["unresolved_refs"]}
        self.assertEqual(reasons, {
            FACT_BPB01: ("99/33", "unknown_drawing"),
            "6EE95": ("99/33", "unknown_drawing"),
            "FFFF": ("6DC25", "handle_not_on_drawing"),
            FACT_MISSING: ("6DC25", "fact_not_found"),
        })


class CrossDrawingSpreadTests(ComponentFixture):
    """A component fact cited on one of its drawings is boxed by the server on the others."""

    def spread(self, result: dict) -> list[dict]:
        return [item for item in self.stored_evidence(result) if item.get("auto_added")]

    def test_a_numbered_slab_cited_on_one_drawing_is_boxed_on_the_other(self) -> None:
        result = self.record_ok(finding([{"drawing_id": "05/33", "fact_refs": [FACT_BPB01], "note": "BPB01 h=600"}]))
        recorded = result["data"]["recorded"][0]
        self.assertEqual(recorded["drawing_ids"], ["6DC25", "6D8D4"])
        self.assertEqual(recorded["also_boxed_on"], ["6D8D4"])
        self.assertEqual(recorded["unresolved_refs"], [])
        cited, added = self.stored_evidence(result)
        self.assertNotIn("auto_added", cited)
        self.assertEqual(cited["boxes"], [RAFT_ON_6DC25])
        self.assertEqual(added, {
            "drawing_id": "6D8D4", "drawing_title": "水池处筏板基础底板配筋图", "handles": [],
            "fact_refs": [FACT_BPB01], "object_refs": [],
            "components": [{"ref": FACT_BPB01, "label": "筏板 BPB01"}],
            "note": None, "boxes": [RAFT_ON_6D8D4], "auto_added": True,
        })
        self.assertIn("另在 06/33 框出同一构件（筏板 BPB01，自动补框）。", result["summary"])
        self.assertEqual(recorded["finding_id"], finding_id_for(
            PROJECT_REF, ENTRY_ID, "筏板 BPB01 厚度与图纸核对",
            [{"drawing_id": "6DC25", "fact_refs": [FACT_BPB01]}], "基础筏板BPB01属大体积混凝土",
        ))
        stored = self.store.get(recorded["finding_id"])
        card = finding_card(stored, drawing_catalog(self.outputs))
        self.assertEqual([row.get("auto_added") for row in card["evidence"]], [None, True])
        self.assertEqual([row.get("auto_added") for row in finding_http_row(stored)["evidence"]], [None, True])
        self.assertEqual(finding_http_row(stored, drawing_id="6D8D4")["boxes"], [RAFT_ON_6D8D4])

    def test_the_added_box_is_revealed_on_the_other_drawing(self) -> None:
        hub = DisplayHub(outputs_dir=self.outputs.parent, cache_root=self.root / "cache", projects_root=self.root)
        commands = hub.bus.subscribe(PROJECT_ID, "client-1")
        reveal = make_reveal_findings_executor(
            hub.port(), findings_store=self.store, compiler_outputs_dir=self.outputs,
        )
        self.record_ok(finding([{"drawing_id": "05/33", "fact_refs": [FACT_BPB01]}]))
        result = reveal({"drawing_id": "06/33"}, tool_context())
        self.assertEqual(result["data"]["display_state"], "accepted", result)
        self.assertEqual(commands.get_nowait()["items"][0]["boxes"], [RAFT_ON_6D8D4])

    def test_citing_every_drawing_or_a_one_drawing_component_adds_nothing(self) -> None:
        both = self.record_ok(finding([
            {"drawing_id": "05/33", "fact_refs": [FACT_BPB01]},
            {"drawing_id": "06/33", "fact_refs": [FACT_BPB01]},
        ]))
        one_drawing = self.record_ok(finding(
            [{"drawing_id": "08/33", "fact_refs": [FACT_KZ1]}, {"drawing_id": "19/33", "fact_refs": [FACT_PANEL]}],
            title="KZ-1 与 7.750 板核对", plan_anchor={"quote": "框架柱KZ-1截面700×700"},
        ))
        single = bpb01_fact()
        single["value"]["occurrences"] = single["value"]["occurrences"][:1]
        self.index.records[FACT_BPB01] = single
        one_slab = self.record_ok(finding([{"drawing_id": "05/33", "fact_refs": [FACT_BPB01]}], title="单图编号板核对"))
        for result in (both, one_drawing, one_slab):
            self.assertEqual(self.spread(result), [])
            self.assertNotIn("also_boxed_on", result["data"]["recorded"][0])
            self.assertNotIn("自动补框", result["summary"])

    def test_notes_handles_and_ledger_objects_are_not_spread(self) -> None:
        note = "ground.structure-extraction-candidate:" + "a" * 32 + "@1"
        self.index.records[note] = ground_fact(note, "structure_extraction_candidate", "6DC25", {"candidate": {
            "property": "durability.impermeability_grade",
            "source": source("6DC25", "80C08", [43600.0, 149300.0, 43660.0, 149303.0]),
            "occurrences": [
                {"drawing_id": "6DC25", "bbox": [43600.0, 149300.0, 43660.0, 149303.0]},
                {"drawing_id": "6D8D4", "bbox": [44600.0, 149100.0, 44700.0, 149104.0]},
            ],
        }})
        self.assertEqual(self.resolve("6D8D4", fact_refs=[note]).fact_refs, (note,))
        record = self.make_record(view_service=fake_views())
        for position, evidence in enumerate((
            {"drawing_id": "05/33", "fact_refs": [note]},
            {"drawing_id": "05/33", "handles": ["6EE95"]},
            {"drawing_id": "05/33", "object_refs": [OBJ_BPB01]},
        )):
            result = self.record_ok(finding([evidence], title=f"非构件证据 {position}"), record=record)
            self.assertEqual(result["data"]["recorded"][0]["drawing_ids"], ["6DC25"], evidence)
            self.assertEqual(self.spread(result), [], evidence)

    def test_a_component_cited_twice_is_added_once_and_revisions_do_not_pile_up(self) -> None:
        evidence = [
            {"drawing_id": "05/33", "fact_refs": [FACT_BPB01], "note": "h=600"},
            {"drawing_id": "05/33", "fact_refs": [FACT_BPB01], "handles": ["6EE95"]},
            {"drawing_id": "06/33", "handles": ["6B8DC"]},
        ]
        first = self.record_ok(finding(evidence))
        second = self.record_ok(finding(evidence))
        self.assertEqual(second["data"]["recorded"][0]["finding_id"], first["data"]["recorded"][0]["finding_id"])
        self.assertEqual(second["data"]["recorded"][0]["revision"], 2)
        self.assertEqual(len(self.stored_evidence(second)), 4)
        self.assertEqual(
            [(item["drawing_id"], item["boxes"]) for item in self.spread(second)], [("6D8D4", [RAFT_ON_6D8D4])],
        )

    def test_spread_stops_at_the_cap_and_skips_a_drawing_without_a_box_quietly(self) -> None:
        from cdm_ir.capabilities import review_findings_tools

        wide = bpb01_fact()
        wide["value"]["occurrences"].extend([
            {"drawing_id": "57C41", "bbox": rounded(KZ1_OUTLINE)},
            {"drawing_id": "239FD", "bbox": PANEL_BBOX},
        ])
        self.index.records[FACT_BPB01] = wide
        with mock.patch.object(review_findings_tools, "SPREAD_ITEMS_MAX", 2):
            capped = self.record_ok(finding([{"drawing_id": "05/33", "fact_refs": [FACT_BPB01]}]))
        self.assertEqual(capped["data"]["recorded"][0]["also_boxed_on"], ["6D8D4", "57C41"])
        wide["value"]["occurrences"][1] = {"drawing_id": "6D8D4", "bbox": [0.0, 0.0, 1.0, 1.0]}
        self.index.records[FACT_BPB01] = wide
        result = self.record_ok(finding([{"drawing_id": "05/33", "fact_refs": [FACT_BPB01]}], title="筏板厚度另一条"))
        recorded = result["data"]["recorded"][0]
        self.assertEqual(recorded["also_boxed_on"], ["57C41", "239FD"])
        self.assertEqual(recorded["unresolved_refs"], [])
        self.assertIn("另在 08/33、19/33 框出同一构件（筏板 BPB01，自动补框）。", result["summary"])
        self.assertFalse(any("未解析" in note for note in result["warnings"]), result["warnings"])


FACT_C40 = fact_ref("cross-sheet-value", "1")
FACT_P_CONFLICT = fact_ref("cross-sheet-value", "2")
NOTE_ON_6DC25 = [43600.0, 149300.0, 43660.0, 149303.0]
NOTE_ON_6D8D4 = [44600.0, 149100.0, 44700.0, 149104.0]


def cross_sheet_value(
    record_id: str, producer: str, subject: dict, prop: str, label: str, value,
    statements: list[tuple[str, str, str, str]],
) -> dict:
    """``cross_sheet_value`` (docs/cross-sheet-completion-design.md §5.3): a value the column /
    slab extractor took from other drawings, placed where its statements are."""

    status = "resolved" if value is not None else "conflict"
    said = [
        {"drawing_id": drawing, "formal_number": SHEETS[drawing][0].zfill(5), "text": text, "handles": [handle],
         "value": stated, "applicability": "applies", "role": "source" if value is not None else "conflicting"}
        for drawing, handle, text, stated in statements
    ]
    occurrences: dict[str, dict] = {}
    for item in said:
        occurrences.setdefault(item["drawing_id"], {
            "drawing_id": item["drawing_id"], "formal_number": item["formal_number"], "handles": [],
        })["handles"].extend(item["handles"])
    record = ground_fact(record_id, "cross_sheet_value", subject["drawing_id"], {
        "property": prop, "status": status, "value": value, "segments": [], "statements": said,
        "rule": "R1.concrete_grade_by_level" if value is not None else "R2.same_attribute",
        "provenance": "cross_sheet", "occurrences": list(occurrences.values()), "label": label, "subject": subject,
    })
    record["producer"] = producer
    return record


class CrossSheetValueBoxTests(ComponentFixture):
    """A ``cross_sheet_value`` is boxed where it was read, never on the member it is for."""

    def setUp(self) -> None:
        super().setUp()
        self.index.records[FACT_C40] = cross_sheet_value(
            FACT_C40, "extract.column_extractor",
            {"kind": "column_instance", "drawing_id": "57C41", "formal_number": "08/33", "members": ["KZ-1"], "count": 1},
            "material.concrete.grade", "混凝土强度等级 C40", "C40",
            [("6D8D4", "6B8DC", "2.柱混凝土强度等级为C40", "C40")],
        )
        self.index.records[FACT_P_CONFLICT] = cross_sheet_value(
            FACT_P_CONFLICT, "extract.slab_extractor",
            {"kind": "marked_slab", "drawing_id": "6DC25", "formal_number": "05/33", "members": ["BPB01"], "count": 1},
            "durability.impermeability_grade", "抗渗等级 多处说法不一", None,
            [("6DC25", "80C08", "抗渗等级P6", "P6"), ("6D8D4", "6B8DC", "抗渗等级P8", "P8")],
        )

    def test_a_value_is_boxed_on_its_statement_and_not_on_the_member_drawing(self) -> None:
        on_note = self.resolve("6D8D4", fact_refs=[FACT_C40])
        self.assertEqual((on_note.fact_refs, [rounded(box) for box in on_note.boxes]), ((FACT_C40,), [NOTE_ON_6D8D4]))
        on_member = self.resolve("57C41", fact_refs=[FACT_C40])
        self.assertEqual((on_member.fact_refs, on_member.boxes), ((), ()))
        self.assertEqual(reasons(on_member), [(FACT_C40, "fact_not_on_drawing")])

    def test_recording_a_value_boxes_the_drawing_it_was_read_from(self) -> None:
        result = self.record_ok(finding(
            [{"drawing_id": "06/33", "fact_refs": [FACT_C40]}],
            title="KZ-1 混凝土强度等级与图纸核对", plan_anchor={"quote": "框架柱KZ-1截面700×700"},
        ))
        recorded = result["data"]["recorded"][0]
        self.assertEqual((recorded["drawing_ids"], recorded["unresolved_refs"]), (["6D8D4"], []))
        self.assertNotIn("also_boxed_on", recorded)
        (cited,) = self.stored_evidence(result)
        self.assertEqual(cited["boxes"], [NOTE_ON_6D8D4])
        self.assertEqual(cited["components"], [{"ref": FACT_C40, "label": "跨图取值 混凝土强度等级 C40"}])

    def test_citing_only_the_member_drawing_rejects_the_finding_with_the_drawings_to_use(self) -> None:
        result = self.record_findings(finding(
            [{"drawing_id": "08/33", "fact_refs": [FACT_C40]}],
            title="KZ-1 混凝土强度等级与图纸核对", plan_anchor={"quote": "框架柱KZ-1截面700×700"},
        ))
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["data"]["rejected"][0]["unresolved_refs"], [{
            "drawing_id": "57C41", "ref": FACT_C40, "reason": "fact_not_on_drawing", "drawings": ["6D8D4"],
        }])

    def test_a_conflict_cited_on_one_drawing_is_boxed_on_every_drawing_that_says_it(self) -> None:
        result = self.record_ok(finding([{"drawing_id": "05/33", "fact_refs": [FACT_P_CONFLICT]}], title="BPB01 抗渗等级多处说法不一"))
        recorded = result["data"]["recorded"][0]
        self.assertEqual((recorded["drawing_ids"], recorded["also_boxed_on"]), (["6DC25", "6D8D4"], ["6D8D4"]))
        cited, added = self.stored_evidence(result)
        self.assertEqual((cited["drawing_id"], cited["boxes"]), ("6DC25", [NOTE_ON_6DC25]))
        self.assertEqual((added["drawing_id"], added["boxes"], added["auto_added"]), ("6D8D4", [NOTE_ON_6D8D4], True))
        self.assertEqual(added["components"], [{"ref": FACT_P_CONFLICT, "label": "跨图取值 抗渗等级 多处说法不一"}])
        self.assertIn("另在 06/33 框出同一取值的其他说法（跨图取值 抗渗等级 多处说法不一，自动补框）。", result["summary"])

    def test_a_withdrawn_value_is_not_boxed(self) -> None:
        self.index.records[FACT_C40]["value"]["publication_status"] = "withdrawn"
        self.assertEqual(reasons(self.resolve("6D8D4", fact_refs=[FACT_C40])), [(FACT_C40, "fact_withdrawn")])


class LegacyRegressionTests(ComponentFixture):
    CASES = (
        ("6D8D4", [], [LEGACY_HANDLE, LEGACY_BBOX, LEGACY_OUTSIDE, LEGACY_OTHER, LEGACY_EDGE,
                       LEGACY_NO_DRAWING, FACT_MISSING]),
        ("6D8D4", ["6b8dc", "81432", "FFFF"], [LEGACY_HANDLE, LEGACY_BBOX]),
        ("6D8D4", ["FFFF"], [LEGACY_OUTSIDE]),
        ("6DC25", ["80B46"], [LEGACY_OTHER, LEGACY_HANDLE]),
        ("ABCDE", ["6B8DC"], [LEGACY_HANDLE]),
    )

    def test_facts_without_display_bbox_resolve_exactly_as_before(self) -> None:
        for drawing, handles, fact_refs in self.CASES:
            with self.subTest(drawing=drawing, handles=handles):
                handles_before, facts_before, rows_before, unresolved_before = legacy_item(
                    self.outputs, drawing, handles, fact_refs, self.index,
                )
                found = self.resolve(drawing, handles=handles, fact_refs=fact_refs)
                self.assertEqual(list(found.handles), handles_before)
                self.assertEqual(list(found.fact_refs), facts_before)
                self.assertEqual([box_list(box) for box in found.boxes], rows_before)
                self.assertEqual([item.ref for item in found.unresolved], unresolved_before)

    def test_legacy_reasons(self) -> None:
        found = self.resolve("6D8D4", fact_refs=[
            LEGACY_HANDLE, LEGACY_BBOX, LEGACY_OUTSIDE, LEGACY_OTHER, LEGACY_EDGE, LEGACY_NO_DRAWING,
        ])
        self.assertEqual(found.handles, ("6B8DC",))
        self.assertEqual(
            [box_list(box) for box in found.boxes][1:],
            [[44800.0, 149200.0, 44900.0, 149210.0], [45700.0, 149700.0, 45707.22, 149747.85]],
        )
        self.assertEqual({item.ref: item.reason for item in found.unresolved}, {
            LEGACY_OUTSIDE: "no_box_on_drawing",
            LEGACY_OTHER: "fact_not_on_drawing",
            LEGACY_NO_DRAWING: "fact_not_on_drawing",
        })

    def test_resolve_fact_boxes_fields_unchanged_for_legacy_facts(self) -> None:
        refs = [LEGACY_HANDLE, LEGACY_BBOX, LEGACY_OUTSIDE, LEGACY_OTHER, LEGACY_EDGE, LEGACY_NO_DRAWING]
        before = legacy_fact_boxes(self.index, refs)
        after = resolve_fact_boxes(self.index, refs)
        self.assertEqual(set(after), set(before))
        for ref, fact in after.items():
            self.assertEqual(
                {"drawing_id": fact.drawing_id, "handle": fact.handle, "box": fact.box}, before[ref], ref,
            )
            self.assertIsNone(fact.display_box)
            self.assertEqual(fact.occurrences, ())
            self.assertEqual(fact.drawings, (fact.drawing_id,))

    def test_component_facts_are_located_by_occurrence_drawings(self) -> None:
        facts = resolve_fact_boxes(self.index, [FACT_BPB01, FACT_BEAM_SHEET_FREE])
        self.assertEqual(list(facts), [FACT_BPB01])
        bpb01 = facts[FACT_BPB01]
        self.assertEqual(bpb01.drawings, ("6DC25", "6D8D4"))
        self.assertEqual(bpb01.display_box, tuple(RAFT_ON_6DC25))
        self.assertEqual(bpb01.occurrence_on("6d8d4").handles, ("81432", "81433", "81434", "81435"))


class ObjectRefTests(ComponentFixture):
    def setUp(self) -> None:
        super().setUp()
        self.views = fake_views()
        self.record = self.make_record(view_service=self.views)

    def test_input_schema_accepts_object_refs_without_a_hard_cap(self) -> None:
        from jsonschema import Draft202012Validator

        from cdm_ir.capabilities.review_findings_tools import _RECORD_INPUT_WITH_LIMITS, _RECORD_VALIDATOR

        for root in (REVIEW_FINDINGS_RECORD_INPUT, _RECORD_INPUT_WITH_LIMITS):
            evidence = root["properties"]["findings"]["items"]["properties"]["evidence"]
            for name in ("handles", "fact_refs", "object_refs"):
                schema = evidence["items"]["properties"][name]
                self.assertNotIn("maxItems", schema, name)
                self.assertEqual(schema["items"], {"type": "string"}, name)
                self.assertIn(f"只解析前 {MAX_OBJECT_REFS_PER_EVIDENCE} 个", schema["description"], name)
        payload = {"inbox_entry_id": ENTRY_ID, "findings": [finding([
            {"drawing_id": "08/33", "object_refs": [f"canonical:column:c{i}" for i in range(20)]},
        ])]}
        self.assertEqual(list(Draft202012Validator(REVIEW_FINDINGS_RECORD_INPUT).iter_errors(payload)), [])
        self.assertEqual(list(_RECORD_VALIDATOR.iter_errors(payload)), [])

    def test_object_resolves_through_its_geometry_fact(self) -> None:
        result = self.record_ok(finding(
            [{"drawing_id": "08/33", "object_refs": [OBJ_KZ1]}],
            title="KZ-1 截面核对", plan_anchor={"quote": "框架柱KZ-1截面700×700"},
        ))
        recorded = result["data"]["recorded"][0]
        self.assertEqual(recorded["resolved_object_refs"], [OBJ_KZ1])
        self.assertEqual(recorded["unresolved_refs"], [])
        evidence = self.stored_evidence(result)[0]
        self.assertEqual(evidence["handles"], ["4B496"])
        self.assertEqual(evidence["fact_refs"], [FACT_KZ1])
        self.assertEqual(evidence["boxes"], [rounded(KZ1_OUTLINE)])

    def test_object_with_occurrences_follows_the_cited_drawing(self) -> None:
        for drawing, outline in (("6DC25", RAFT_ON_6DC25), ("6D8D4", RAFT_ON_6D8D4)):
            found = self.resolve(drawing, object_refs=[OBJ_BPB01], view_service=self.views)
            self.assertEqual(found.object_refs, (OBJ_BPB01,), drawing)
            self.assertEqual([box_list(box) for box in found.boxes], [outline], drawing)

    def test_sheet_free_geometry_uses_only_its_handles_on_the_cited_sheet(self) -> None:
        found = self.resolve("239FD", object_refs=[OBJ_BEAM], view_service=self.views)
        self.assertEqual(found.object_refs, (OBJ_BEAM,))
        self.assertEqual(found.fact_refs, (FACT_BEAM_SHEET_FREE,))
        self.assertEqual([box_list(box) for box in found.boxes], [[41200.0, 145000.0, 41204.3, 145031.0]])
        self.assertNotIn(BUILDING_LOCAL_BBOX, [box_list(box) for box in found.boxes])

    def test_reject_paths_carry_reasons(self) -> None:
        found = self.resolve(
            "57C41",
            object_refs=[OBJ_BPB01, OBJ_BEAM, OBJ_BEAM_BARE, OBJ_LOST, OBJ_UNBOUND, OBJ_FOREIGN, "canonical:column:nope"],
            view_service=self.views,
        )
        self.assertEqual(found.boxes, ())
        self.assertEqual(found.object_refs, ())
        self.assertEqual({item.ref: (item.reason, item.drawings) for item in found.unresolved}, {
            OBJ_BPB01: ("object_not_on_drawing", ("6DC25", "6D8D4")),
            OBJ_BEAM: ("object_not_on_drawing", ("239FD",)),
            OBJ_BEAM_BARE: ("geometry_not_sheet_coordinates", ()),
            OBJ_LOST: ("object_without_geometry", ()),
            OBJ_UNBOUND: ("object_without_geometry", ()),
            OBJ_FOREIGN: ("object_without_geometry", ()),
            "canonical:column:nope": ("object_not_found", ()),
        })

    def test_box_outside_the_frame_on_its_own_drawing_is_no_box(self) -> None:
        self.index.records[FACT_KZ1] = ground_fact(FACT_KZ1, "column_instance", "57C41", {
            "source": source("57C41", None, [1.0, 1.0, 2.0, 2.0]),
        })
        found = self.resolve("57C41", object_refs=[OBJ_KZ1], view_service=self.views)
        self.assertEqual([(item.ref, item.reason) for item in found.unresolved], [(OBJ_KZ1, "no_box_on_drawing")])

    def test_ledger_unavailable(self) -> None:
        for views in (None, object(), fake_views(broken=True)):
            found = self.resolve("57C41", object_refs=[OBJ_KZ1], view_service=views)
            self.assertEqual(
                [(item.ref, item.reason) for item in found.unresolved], [(OBJ_KZ1, "ledger_unavailable")], views,
            )
        unreadable = fake_views()
        unreadable.ledger_store = None
        self.assertEqual(object_geometry_refs(unreadable, [OBJ_KZ1])[OBJ_KZ1].reason, "ledger_unavailable")

    def test_finding_with_only_unresolvable_objects_is_rejected(self) -> None:
        result = self.record_findings(finding([{"drawing_id": "08/33", "object_refs": [OBJ_BEAM_BARE]}]))
        self.assertEqual(result["status"], "error")
        rejected = result["data"]["rejected"][0]
        self.assertEqual(rejected["reason"], "evidence_unresolved")
        self.assertEqual(rejected["unresolved_refs"], [
            {"drawing_id": "57C41", "ref": OBJ_BEAM_BARE, "reason": "geometry_not_sheet_coordinates"},
        ])

    def test_object_refs_over_the_cap_are_clamped_with_a_warning(self) -> None:
        refs = [*(f"canonical:column:c{i}" for i in range(MAX_OBJECT_REFS_PER_EVIDENCE)), OBJ_KZ1]
        result = self.record_ok(finding(
            [{"drawing_id": "08/33", "object_refs": refs, "fact_refs": [FACT_KZ1]}],
            title="KZ-1 截面核对", plan_anchor={"quote": "框架柱KZ-1截面700×700"},
        ))
        self.assertIn(
            "引用列表超过 12 个，只解析了前 12 个：findings[0].evidence[0].object_refs 有 13 个；"
            "其余 1 个引用未解析（逐条列在 unresolved_refs，reason=ref_over_list_cap），"
            "需要时拆成多项证据或多条问题。",
            result["warnings"],
        )
        recorded = result["data"]["recorded"][0]
        self.assertEqual(recorded["resolved_object_refs"], [])
        rows = recorded["unresolved_refs"]
        self.assertEqual(len(rows), MAX_OBJECT_REFS_PER_EVIDENCE + 1)
        self.assertEqual({row["reason"] for row in rows[:-1]}, {"object_not_found"})
        self.assertEqual(rows[-1], {"ref": OBJ_KZ1, "drawing_id": "57C41", "reason": "ref_over_list_cap"})

    def test_findings_executors_wire_the_view_service(self) -> None:
        record = findings_executors(
            findings_store=self.store,
            plan_inbox=self.inbox,
            compiler_outputs_dir=self.outputs,
            index=self.index,
            view_service=self.views,
        )[RECORD_ID]
        result = self.record_ok(finding(
            [{"drawing_id": "05/33", "object_refs": [OBJ_BPB01]}],
        ), record=record)
        self.assertEqual(result["data"]["recorded"][0]["resolved_object_refs"], [OBJ_BPB01])
        self.assertEqual(self.stored_evidence(result)[0]["boxes"], [RAFT_ON_6DC25])

    def test_object_refs_resolve_through_tool_runtime(self) -> None:
        from cdm_ir.capabilities.models import GroundedAction
        from cdm_ir.capabilities.runtime import ToolRuntime
        from cdm_ir.vnext.ports import build_capability_registry

        registry = build_capability_registry(
            self.index, plan_inbox=self.inbox, compiler_outputs_dir=self.outputs, findings_store=self.store,
            view_service=fake_views(), view_scope=RecordScope(project_ref=PROJECT_REF),
        )
        spec, _executor = registry.resolve(RECORD_ID, "1.0.0")
        digest = hashlib.sha256(RECORD_ID.encode("utf-8")).hexdigest()
        action = GroundedAction(
            action_id=f"test:{RECORD_ID}",
            goal="component evidence test",
            capability_id=RECORD_ID,
            capability_version=spec.version,
            parameters={"inbox_entry_id": ENTRY_ID, "findings": [finding([
                {"drawing_id": "05/33", "fact_refs": [FACT_BPB01], "object_refs": [OBJ_BPB01]},
            ])]},
            scope=RecordScope(project_ref=PROJECT_REF),
            allowed_fact_refs=("desktop:empty-context", FACT_BPB01),
            allowed_object_types=(),
            allowed_properties=(),
            required_validators=spec.validators,
            skill_ref="constitution.grounded",
            skill_content_hash=digest,
            context_snapshot_hash=digest,
            schema_content_hashes=(digest,),
            model_version_hash=digest,
            session_ref=SESSION_REF,
        )
        output = ToolRuntime(registry).execute(action).output
        self.assertEqual(output["status"], "ok", output)
        recorded = output["data"]["recorded"][0]
        self.assertEqual(self.stored_evidence(output)[0]["boxes"], [RAFT_ON_6DC25])
        self.assertEqual(recorded["resolved_object_refs"], [OBJ_BPB01])
        self.assertEqual(recorded["unresolved_refs"], [])


class BuildingModelObjectTests(unittest.TestCase):
    """Real ProjectRuntime + building-model import: beam geometry is building-local."""

    def setUp(self) -> None:
        from cdm_ir.vnext.building_model_import import import_building_model
        from cdm_ir.vnext.runtime import ProjectRuntime

        self._tmp = tempfile.TemporaryDirectory(prefix="cdm-ir-evidence-ledger-")
        self.root = Path(self._tmp.name)
        self.outputs = build_outputs(self.root)
        self.runtime = ProjectRuntime.initialize(self.root / "project", PROJECT_REF)
        model = self.root / "compiler"
        write_jsonl(model / "building-model" / "building_objects.jsonl", [
            self.beam("beam-instance:0001", ["5E7B3", "5EA4B", "cad:5E7B3", "cad:5EA4B"]),
            self.beam("beam-instance:0002", None),
        ])
        with contextlib.redirect_stderr(io.StringIO()):
            report = import_building_model(self.runtime, model)
        self.assertEqual([item.decision for item in report.objects], ["accepted", "accepted"])
        self.index = FakeGroundIndex([item.to_record() for item in self.runtime.ground.iter_records()])
        self.store = ReviewFindingsStore(self.root / "review" / "findings.jsonl", project_ref=PROJECT_REF)
        self.executor = make_findings_record_executor(
            findings_store=self.store,
            plan_inbox=MemoryPlanInbox([inbox_document(build_plan_docx())]),
            compiler_outputs_dir=self.outputs,
            bound_index=self.index,
            view_service=self.runtime.views,
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    @staticmethod
    def beam(object_id: str, entity_refs: list[str] | None) -> dict:
        row = {
            "schema_version": "0.1.0", "object_type": "BeamInstance", "object_id": object_id, "revision": 1,
            "axis": {"orientation": "y", "start": [648.108, -368.293], "end": [648.108, -58.28],
                     "length": 310.0, "unit": "mm"},
            "coordinate_frame_ref": "coordinate-frame:demo:building-local",
        }
        if entity_refs is not None:
            row["source_entity_refs"] = entity_refs
        return row

    def record_findings(self, evidence: list[dict]) -> dict:
        return self.executor({"inbox_entry_id": ENTRY_ID, "findings": [finding(
            evidence, title="7.750 梁板同时浇筑", plan_anchor={"quote": "梁板同时浇筑"},
        )]}, tool_context())

    def test_beam_object_draws_its_cad_lines_not_the_building_local_bbox(self) -> None:
        key = "canonical:beam:beam-instance:0001"
        geometry = object_geometry_refs(self.runtime.views, [key])[key]
        self.assertEqual(geometry.fact_refs, ("ground:building-model:geometry:beam-instance:0001@1",))
        self.assertEqual(self.index.get(geometry.fact_refs[0])["value"]["bbox"], BUILDING_LOCAL_BBOX)
        result = self.record_findings([{"drawing_id": "19/33", "object_refs": [key]}])
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(result["data"]["recorded"][0]["resolved_object_refs"], [key])
        evidence = self.store.get(result["data"]["recorded"][0]["finding_id"])["evidence"][0]
        self.assertEqual(evidence["fact_refs"], list(geometry.fact_refs))
        self.assertEqual(evidence["boxes"], [[41200.0, 145000.0, 41204.3, 145031.0]])

    def test_beam_object_reject_paths(self) -> None:
        result = self.record_findings([
            {"drawing_id": "08/33", "object_refs": ["canonical:beam:beam-instance:0001"]},
            {"drawing_id": "19/33", "object_refs": ["canonical:beam:beam-instance:0002", "canonical:beam:none"]},
        ])
        self.assertEqual(result["status"], "error")
        rows = result["data"]["rejected"][0]["unresolved_refs"]
        self.assertEqual([(row["ref"], row["drawing_id"], row["reason"]) for row in rows], [
            ("canonical:beam:beam-instance:0001", "57C41", "object_not_on_drawing"),
            ("canonical:beam:beam-instance:0002", "239FD", "geometry_not_sheet_coordinates"),
            ("canonical:beam:none", "239FD", "object_not_found"),
        ])

    def test_accepted_objects_fast_path_matches_get_object(self) -> None:
        keys = ["canonical:beam:beam-instance:0001", "canonical:beam:beam-instance:0002", "canonical:beam:none"]
        views = self.runtime.views
        slow = SimpleNamespace(get_object=views.get_object, ledger_store=views.ledger_store)
        self.assertEqual(object_geometry_refs(views, keys), object_geometry_refs(slow, keys))


def add_entities(outputs: Path, drawing: str, rows: list[dict]) -> None:
    path = outputs / "presenter-view" / "sheets" / drawing / "entities.jsonl"
    with path.open("a", encoding="utf-8") as handle:
        handle.write("".join(json.dumps(row) + "\n" for row in rows))


def trusted(record: dict, producer: str = "extract.slab_extractor", origin: str = "deterministic") -> dict:
    return {**record, "record_type": "GroundFact", "origin": origin, "producer": producer}


def geometry_ref(digit: str) -> str:
    return "ground:building-model:geometry:beam-instance:" + digit * 24 + "@1"


def views_for(objects: dict[str, list[str]]) -> FakeViews:
    """One binding per object, bound to the given geometry facts."""

    bindings = [
        geometry_binding(f"geometry-binding:{key}@1", key, facts) for key, facts in objects.items()
    ]
    return FakeViews({key: [f"geometry-binding:{key}@1"] for key in objects}, bindings)


def legacy_finding_id(project_ref, inbox_entry_id, title, evidence, quote) -> str:
    """``finding_id_for`` before round 2, copied for the identity comparison."""

    pairs = sorted({
        f"{item.get('drawing_id')}:{handle}"
        for item in evidence
        for handle in (item.get("handles") or ())
        if str(item.get("drawing_id") or "").strip() and str(handle or "").strip()
    })
    material = "|".join((
        str(project_ref or ""), str(inbox_entry_id or ""), str(title or ""), ",".join(pairs), str(quote or ""),
    ))
    return "rf-" + hashlib.sha256(material.encode("utf-8")).hexdigest()[:12]


def reasons(found) -> list[tuple]:
    return [(item.ref, item.reason) for item in found.unresolved]


class TrustAllowlistTests(ComponentFixture):
    """m8: coordinates only from drawing-side extractor facts and presenter handles."""

    PANEL = fact_ref("slab-panel", "1")

    def put(self, **meta) -> dict:
        record = trusted(panel_fact(self.PANEL))
        record.update(meta)
        self.index.records[self.PANEL] = record
        return record

    def test_extractor_fact_is_boxed(self) -> None:
        self.put()
        found = self.resolve("239FD", fact_refs=[self.PANEL])
        self.assertEqual([box_list(box) for box in found.boxes], [PANEL_BBOX])
        self.assertEqual(found.unresolved, ())

    def test_plan_inbox_assist_and_findings_records_never_give_coordinates(self) -> None:
        cases = {
            "plan claim": {"fact_kind": "plan_structure_claim", "producer": "plan.intake"},
            "plan producer": {"producer": "plan.intake"},
            "assist origin": {"origin": "llm"},
            "llm producer": {"producer": "llm.assist"},
            "findings record": {"record_type": "ReviewFinding"},
            "geometry from another writer": {"fact_kind": "cad_geometry_profile", "producer": "extract.axis_grid"},
        }
        for name, meta in cases.items():
            with self.subTest(name):
                self.put(**meta)
                found = self.resolve("239FD", fact_refs=[self.PANEL])
                self.assertEqual(found.boxes, ())
                self.assertEqual(reasons(found), [(self.PANEL, "fact_not_drawing_evidence")])
                self.assertNotIn(self.PANEL, resolve_fact_boxes(self.index, [self.PANEL]))

    def test_scheme_role_and_withdrawn_facts(self) -> None:
        scheme = trusted(
            legacy_candidate(LEGACY_BBOX, "6D8D4", None, [44800.0, 149200.0, 44900.0, 149210.0]),
            producer="extract.structure_specialist_ground",
        )
        scheme["value"]["candidate"]["source_role"] = "scheme"
        self.index.records[LEGACY_BBOX] = scheme
        self.assertEqual(
            reasons(self.resolve("6D8D4", fact_refs=[LEGACY_BBOX])), [(LEGACY_BBOX, "fact_not_drawing_evidence")],
        )
        self.put()["value"]["publication_status"] = "withdrawn"
        self.assertEqual(reasons(self.resolve("239FD", fact_refs=[self.PANEL])), [(self.PANEL, "fact_withdrawn")])

    def test_object_bound_to_an_untrusted_fact_is_refused(self) -> None:
        self.index.records[FACT_KZ1] = trusted(column_fact(), producer="extract.column_extractor", origin="llm")
        found = self.resolve("57C41", object_refs=[OBJ_KZ1], view_service=fake_views())
        self.assertEqual(found.boxes, ())
        self.assertEqual(reasons(found), [(OBJ_KZ1, "fact_not_drawing_evidence")])

    def test_tool_reports_the_refusal_in_plain_chinese(self) -> None:
        self.put(origin="llm")
        result = self.record_ok(finding([
            {"drawing_id": "19/33", "fact_refs": [self.PANEL]},
            {"drawing_id": "05/33", "fact_refs": [FACT_BPB01]},
        ]))
        warning = next(note for note in result["warnings"] if "未解析出图框" in note)
        self.assertIn("不是已批准的图纸提取工具写的事实（如方案、资料、推断或审查记录），不能画框 1 个", warning)

    def test_envelope_fields_are_required(self) -> None:
        for name in ("record_type", "origin", "producer"):
            with self.subTest(missing=name):
                del self.put()[name]
                self.assertEqual(
                    reasons(self.resolve("239FD", fact_refs=[self.PANEL])), [(self.PANEL, "fact_not_drawing_evidence")],
                )
        for producer in (None, "", " ", "extract.llm_assist", "extract.unknown_tool", "plan.intake", "building-model-importer"):
            with self.subTest(producer=producer):
                self.put(producer=producer)
                self.assertEqual(
                    reasons(self.resolve("239FD", fact_refs=[self.PANEL])), [(self.PANEL, "fact_not_drawing_evidence")],
                )

    def test_writers_follow_the_catalog_approval(self) -> None:
        self.put()
        unapproved = catalog.APPROVED_GROUND_WRITERS - COLUMN_SLAB_WRITERS
        with mock.patch.object(catalog, "APPROVED_GROUND_WRITERS", unapproved):
            self.assertEqual(approved_drawing_writers(), DRAWING_SIDE_WRITERS - COLUMN_SLAB_WRITERS)
            self.assertEqual(
                reasons(self.resolve("239FD", fact_refs=[self.PANEL])), [(self.PANEL, "fact_not_drawing_evidence")],
            )
        self.assertEqual(reasons(self.resolve("239FD", fact_refs=[self.PANEL])), [])
        self.assertTrue({"plan.intake", "compute.measure_distance"}.isdisjoint(approved_drawing_writers()))

    def test_approved_drawing_fact_of_a_kind_without_boxes(self) -> None:
        self.put(fact_kind="title_block", producer="extract.title_block_extractor")
        self.assertEqual(reasons(self.resolve("239FD", fact_refs=[self.PANEL])), [(self.PANEL, "fact_kind_not_boxed")])


class DrawingIsolationTests(ComponentFixture):
    """M1: a component is boxed only on the drawing that holds it."""

    SPLIT = geometry_ref("3")
    MULTI = geometry_ref("4")
    ONLY_MULTI = geometry_ref("5")
    TIE = geometry_ref("6")

    def setUp(self) -> None:
        super().setUp()
        add_entities(self.outputs, "239FD", [{"handle": "AAA01", "bbox": [41300.0, 145100.0, 41301.0, 145101.0]}])
        add_entities(self.outputs, "57C41", [{"handle": "AAA01", "bbox": [38500.0, 148300.0, 38501.0, 148301.0]}])
        for ref, handles in (
            (self.SPLIT, ["5E7B3", "5EA4B", "4B496"]),
            (self.MULTI, ["AAA01", "4B496"]),
            (self.ONLY_MULTI, ["AAA01"]),
            (self.TIE, ["5E7B3", "4B496"]),
        ):
            self.index.records[ref] = building_geometry_fact(ref, handles)
        self.views = views_for({
            "canonical:beam:split": [self.SPLIT],
            "canonical:beam:multi": [self.MULTI],
            "canonical:beam:only-multi": [self.ONLY_MULTI],
            "canonical:beam:tie": [self.TIE],
        })

    def test_geometry_is_boxed_only_on_the_drawing_holding_most_of_its_handles(self) -> None:
        home = self.resolve("239FD", object_refs=["canonical:beam:split"], view_service=self.views)
        self.assertEqual([box_list(box) for box in home.boxes], [[41200.0, 145000.0, 41204.3, 145031.0]])
        away = self.resolve("57C41", object_refs=["canonical:beam:split"], view_service=self.views)
        self.assertEqual(away.boxes, ())
        self.assertEqual(
            [(item.ref, item.reason, item.drawings) for item in away.unresolved],
            [("canonical:beam:split", "object_not_on_drawing", ("239FD",))],
        )
        cited = self.resolve("57C41", fact_refs=[self.SPLIT])
        self.assertEqual(
            [(item.ref, item.reason, item.drawings) for item in cited.unresolved],
            [(self.SPLIT, "fact_not_on_drawing", ("239FD",))],
        )

    def test_handles_on_several_sheets_are_ignored(self) -> None:
        home = self.resolve("57C41", object_refs=["canonical:beam:multi"], view_service=self.views)
        self.assertEqual([box_list(box) for box in home.boxes], [rounded(KZ1_OUTLINE)])
        away = self.resolve(
            "239FD", object_refs=["canonical:beam:multi", "canonical:beam:only-multi"], view_service=self.views,
        )
        self.assertEqual(away.boxes, ())
        self.assertEqual({item.ref: (item.reason, item.drawings) for item in away.unresolved}, {
            "canonical:beam:multi": ("object_not_on_drawing", ("57C41",)),
            "canonical:beam:only-multi": ("handle_ambiguous_on_drawing", ()),
        })

    def test_tied_drawings_are_all_homes(self) -> None:
        for drawing, box in (("239FD", BEAM_LINES["5E7B3"]), ("57C41", rounded(KZ1_OUTLINE))):
            found = self.resolve(drawing, object_refs=["canonical:beam:tie"], view_service=self.views)
            self.assertEqual([box_list(item) for item in found.boxes], [box], drawing)

    def test_a_box_carried_by_building_geometry_is_never_drawn(self) -> None:
        ref = geometry_ref("7")
        views = views_for({"canonical:beam:boxed": [ref]})
        for handles, reason in (
            ([], "geometry_not_sheet_coordinates"),
            (["FEED1"], "fact_not_on_drawing"),
            (["AAA01"], "handle_ambiguous_on_drawing"),
        ):
            with self.subTest(handles=handles):
                record = building_geometry_fact(ref, handles)
                record["value"]["source"] = {"bbox": [41300.0, 145100.0, 41310.0, 145110.0]}
                self.index.records[ref] = record
                found = self.resolve(
                    "239FD", fact_refs=[ref], object_refs=["canonical:beam:boxed"], view_service=views,
                )
                self.assertEqual(found.boxes, ())
                self.assertEqual(reasons(found)[0], (ref, reason))
                self.assertEqual(found.object_refs, ())

    def test_cad_entity_ref_naming_another_drawing_is_not_boxed_here(self) -> None:
        found = self.resolve("6D8D4", handles=["cad-entity:57C41:81432", "cad-entity:6d8d4:81433"])
        self.assertEqual(found.handles, ("81433",))
        self.assertEqual(
            [(item.ref, item.reason, item.drawings) for item in found.unresolved],
            [("81432", "handle_not_on_drawing", ("57C41",))],
        )
        self.assertEqual(resolve_handle_boxes(self.outputs, "6D8D4", ["cad-entity:57C41:81432"]).boxes, {})


class AmbiguousHandleTests(ComponentFixture):
    """A handle drawn in several block occurrences on one sheet has no single position."""

    BLOCK = "ground.structure-extraction-candidate:" + "b" * 32 + "@1"

    def setUp(self) -> None:
        super().setUp()
        add_entities(self.outputs, "6DC25", [
            {"handle": "B1C01", "bbox": [43300.0, 149000.0, 43310.0, 149010.0], "occurrence_id": "insert:1"},
            {"handle": "B1C01", "bbox": [44000.0, 149600.0, 44010.0, 149610.0], "occurrence_id": "insert:2"},
            {"handle": "DD01", "bbox": [43400.0, 149100.0, 43401.0, 149101.0], "occurrence_id": "insert:3"},
            {"handle": "DD01", "bbox": [43400.5, 149100.5, 43401.5, 149101.5], "occurrence_id": "insert:3"},
        ])

    def test_direct_handle(self) -> None:
        found = self.resolve("6DC25", handles=["B1C01", "DD01"])
        self.assertEqual(found.handles, ("DD01",))
        self.assertEqual([box_list(box) for box in found.boxes], [[43400.0, 149100.0, 43401.5, 149101.5]])
        self.assertEqual(reasons(found), [("B1C01", "handle_ambiguous_on_drawing")])

    def test_source_handle_falls_back_to_the_source_bbox(self) -> None:
        self.index.records[self.BLOCK] = legacy_candidate(
            self.BLOCK, "6DC25", "B1C01", [43500.0, 149300.0, 43520.0, 149310.0],
        )
        found = self.resolve("6DC25", fact_refs=[self.BLOCK])
        self.assertEqual(found.handles, ())
        self.assertEqual([box_list(box) for box in found.boxes], [[43500.0, 149300.0, 43520.0, 149310.0]])

    def test_occurrence_handles_skip_the_ambiguous_one(self) -> None:
        record = bpb01_fact(display_bbox=None, occurrence_bboxes=False)
        record["value"]["occurrences"][0]["outline_handles"] = ["B1C01", "80B46"]
        self.index.records[FACT_BPB01] = record
        found = self.resolve("6DC25", fact_refs=[FACT_BPB01])
        self.assertEqual([box_list(box) for box in found.boxes], [[43499.46, 149229.12, 44023.46, 149229.12]])


class BoxHygieneTests(ComponentFixture):
    """M2 and nits 1, 2, 5: per-handle clusters, frame-scale boxes, clamping."""

    HUGE = "ground.structure-extraction-candidate:" + "c" * 32 + "@1"
    LARGE = "ground.structure-extraction-candidate:" + "d" * 32 + "@1"
    WIDE_EDGE = fact_ref("slab-panel", "2")

    def test_far_apart_occurrence_handles_give_separate_boxes(self) -> None:
        record = bpb01_fact(occurrence_bboxes=False)
        record["value"]["occurrences"][1]["outline_handles"] = ["81432", "6B8DC"]
        self.index.records[FACT_BPB01] = record
        found = self.resolve("6D8D4", fact_refs=[FACT_BPB01])
        self.assertEqual([box_list(box) for box in found.boxes], [
            [44612.19, 149381.33, 45136.19, 149381.33], [44600.0, 149100.0, 44700.0, 149104.0],
        ])

    def test_frame_scale_handle_is_not_boxed(self) -> None:
        add_entities(self.outputs, "6D8D4", [
            {"handle": "FA0001", "bbox": SHEETS["6D8D4"][2]},
            *rect_lines(["ED01", "ED02", "ED03", "ED04"], SHEETS["6D8D4"][2]),
        ])
        found = self.resolve("6D8D4", handles=["FA0001", "6B8DC"])
        self.assertEqual(found.handles, ("6B8DC",))
        self.assertEqual(reasons(found), [("FA0001", "box_too_large")])
        record = bpb01_fact(occurrence_bboxes=False)
        record["value"]["occurrences"][1]["outline_handles"] = ["ED01", "ED02", "ED03", "ED04"]
        self.index.records[FACT_BPB01] = record
        self.assertEqual(reasons(self.resolve("6D8D4", fact_refs=[FACT_BPB01])), [(FACT_BPB01, "box_too_large")])
        record["value"]["occurrences"][1]["outline_handles"] = ["FA0001", "81432", "81433", "81434", "81435"]
        found = self.resolve("6D8D4", fact_refs=[FACT_BPB01])
        self.assertEqual([box_list(box) for box in found.boxes], [RAFT_ON_6D8D4])

    def test_declared_boxes_over_half_the_frame(self) -> None:
        self.index.records[self.HUGE] = legacy_candidate(self.HUGE, "6D8D4", None, [0.0, 0.0, 1.0e9, 1.0e9])
        self.index.records[self.LARGE] = legacy_candidate(
            self.LARGE, "6D8D4", None, [44518.22, 148906.85, 44518.22 + 713.4, 148906.85 + 555.0],
        )
        found = self.resolve("6D8D4", fact_refs=[self.HUGE, self.LARGE])
        self.assertEqual(reasons(found), [(self.HUGE, "box_too_large")])
        self.assertEqual(len(found.boxes), 1)
        bare = panel_fact(FACT_PANEL, display_bbox=[0.0, 0.0, 1.0e9, 1.0e9])
        bare["value"]["source"].update(handle=None, bbox=None)
        self.index.records[FACT_PANEL] = bare
        self.assertEqual(reasons(self.resolve("239FD", fact_refs=[FACT_PANEL])), [(FACT_PANEL, "box_too_large")])
        self.index.records[FACT_PANEL] = panel_fact(FACT_PANEL, display_bbox=[0.0, 0.0, 1.0e9, 1.0e9])
        fallback = self.resolve("239FD", fact_refs=[FACT_PANEL])
        self.assertEqual(fallback.handles, ("6B9D",))

    def test_clamp_rules(self) -> None:
        frame = tuple(SHEETS["6DC25"][2])
        self.assertIsNone(clamp_box((44399.55, 149000.0, 44500.0, 149100.0), frame))
        self.assertEqual(clamp_box((43300.0, 149000.0, 43300.0, 149100.0), frame), (43300.0, 149000.0, 43300.0, 149100.0))
        self.assertIsNone(clamp_box((43300.0, 149000.0, 43310.0, 149010.0), None))
        self.assertTrue(box_too_large(clamp_box((-1e12, -1e12, 1e12, 1e12), frame), frame))
        self.assertFalse(box_too_large((0.0, 0.0, 1e9, 1e9), None))

    def test_boxes_equal_after_clamping_are_drawn_once(self) -> None:
        self.index.records[self.WIDE_EDGE] = panel_fact(self.WIDE_EDGE, display_bbox=[41800.0, 144900.0, 42000.0, 144950.0])
        found = self.resolve("239FD", fact_refs=[FACT_PANEL_EDGE, self.WIDE_EDGE])
        self.assertEqual(found.fact_refs, (FACT_PANEL_EDGE, self.WIDE_EDGE))
        self.assertEqual([box_list(box) for box in found.boxes], [[41800.0, 144900.0, 41859.8416, 144950.0]])

    def test_non_finite_coordinates_are_rejected(self) -> None:
        for bad in ([float("nan"), 0.0, 1.0, 1.0], [0.0, 0.0, float("inf"), 1.0], [0.0, float("-inf"), 1.0, 1.0]):
            self.assertIsNone(coerce_box(bad), bad)

    def test_clusters_merge_transitively(self) -> None:
        boxes = [(0.0, 0.0, 1.0, 1.0), (3.0, 0.0, 4.0, 1.0), (10.0, 0.0, 11.0, 1.0), (1.8, 0.0, 2.2, 1.0)]
        self.assertEqual(cluster_boxes(boxes, 1.0), [(0.0, 0.0, 4.0, 1.0), (10.0, 0.0, 11.0, 1.0)])
        self.assertEqual(cluster_boxes(boxes[:2], 0.0), boxes[:2])


class BoxCapTests(ComponentFixture):
    """M2: at most 36 boxes per evidence item, every resolved ref keeps one."""

    def setUp(self) -> None:
        super().setUp()
        rows: list[dict] = []
        objects: dict[str, list[str]] = {}
        for i in range(12):
            handles = [f"C{i:02X}{j}" for j in range(5)]
            for j, handle in enumerate(handles):
                x = 40700.0 + i * 90 + j * 15
                rows.append({"handle": handle, "bbox": [x, 145000.0, x + 1.0, 145001.0]})
            fact = f"ground:building-model:geometry:beam-instance:{i:024d}@1"
            self.index.records[fact] = building_geometry_fact(fact, handles)
            objects[f"canonical:beam:capped-{i:02d}"] = [fact]
        add_entities(self.outputs, "239FD", rows)
        self.objects = list(objects)
        self.views = views_for(objects)

    def test_round_robin_keeps_one_box_per_ref(self) -> None:
        found = self.resolve("239FD", object_refs=self.objects, view_service=self.views)
        self.assertEqual(len(found.boxes), MAX_BOXES_PER_EVIDENCE)
        self.assertEqual(found.dropped_boxes, 12 * 5 - MAX_BOXES_PER_EVIDENCE)
        self.assertEqual(found.object_refs, tuple(self.objects))
        drawn = {divmod(round(box[0] - 40700.0), 90) for box in found.boxes}
        self.assertEqual(drawn, {(i, j * 15) for i in range(12) for j in range(3)})

    def test_object_with_several_geometry_facts_is_one_group(self) -> None:
        facts = [f"ground:building-model:geometry:beam-instance:{i:024d}@1" for i in range(12)]
        views = views_for({"canonical:beam:all": facts, "canonical:column:kz1-like": [facts[0]]})
        found = self.resolve(
            "239FD", object_refs=["canonical:beam:all", "canonical:column:kz1-like"], view_service=views,
        )
        self.assertEqual(found.object_refs, ("canonical:beam:all", "canonical:column:kz1-like"))
        self.assertEqual(len(found.boxes), MAX_BOXES_PER_EVIDENCE)

    def test_an_object_with_many_facts_takes_one_turn_under_the_cap(self) -> None:
        facts = [f"ground:building-model:geometry:beam-instance:{i:024d}@1" for i in range(12)]
        views = views_for({"canonical:beam:most": facts[:11], "canonical:beam:last": facts[11:]})
        found = self.resolve(
            "239FD", object_refs=["canonical:beam:most", "canonical:beam:last"], view_service=views,
        )
        drawn = {divmod(round(box[0] - 40700.0), 90) for box in found.boxes}
        self.assertEqual(len(found.boxes), MAX_BOXES_PER_EVIDENCE)
        self.assertLessEqual({(11, j * 15) for j in range(5)}, drawn)

    def test_resolved_lists_are_capped_per_row_and_per_call(self) -> None:
        handles = [f"C{i:02X}{j}" for i in range(12) for j in range(5)]
        groups = [handles[:24], handles[24:48], handles[48:]]
        result = self.record_ok(*(
            finding([{"drawing_id": "19/33", "handles": group[start:start + 12]}
                     for start in range(0, len(group), 12)], title=f"梁端节点 {k}")
            for k, group in enumerate(groups)
        ))
        rows = result["data"]["recorded"]
        self.assertEqual([len(row["resolved_handles"]) for row in rows], [20, 20, 0])
        self.assertEqual([row.get("unlisted") for row in rows], [
            "resolved_handles 另有 4 个未列出。",
            "resolved_handles 另有 4 个未列出。",
            "resolved_handles 另有 12 个未列出。",
        ])
        self.assertEqual(self.stored_evidence(result, 2)[0]["handles"], handles[48:])

    def test_tool_warns_about_boxes_beyond_the_cap(self) -> None:
        result = self.record_ok(
            finding([{"drawing_id": "19/33", "object_refs": self.objects}],
                    title="7.750 梁板同时浇筑", plan_anchor={"quote": "梁板同时浇筑"}),
            record=self.make_record(view_service=self.views),
        )
        self.assertIn(
            "每项证据最多画 36 个框（每个引用至少一个），超出的未画出：findings[0].evidence[0] 少画 24 个。",
            result["warnings"],
        )
        self.assertEqual(len(self.stored_evidence(result)[0]["boxes"]), MAX_BOXES_PER_EVIDENCE)
        self.assertEqual(len(result["data"]["recorded"][0]["resolved_object_refs"]), 12)


class IdentityTests(ComponentFixture):
    """M3: handle-less findings no longer collide; duplicates in one call are reported."""

    PANEL_QUOTE = {"quote": "标高7.750m处现浇板厚120mm"}

    def test_handle_less_findings_citing_different_components_get_different_ids(self) -> None:
        first = self.record_ok(finding([{"drawing_id": "19/33", "fact_refs": [FACT_PANEL]}],
                                       title="板厚核对", plan_anchor=self.PANEL_QUOTE))
        second = self.record_ok(finding([{"drawing_id": "19/33", "fact_refs": [FACT_PANEL_EDGE]}],
                                        title="板厚核对", plan_anchor=self.PANEL_QUOTE))
        one, two = first["data"]["recorded"][0], second["data"]["recorded"][0]
        self.assertNotEqual(one["finding_id"], two["finding_id"])
        self.assertEqual((one["revision"], two["revision"]), (1, 1))
        self.assertEqual(len(self.store.latest()), 2)

    def test_ids_from_handle_evidence_are_unchanged(self) -> None:
        with_handles = [
            {"drawing_id": "6DC25", "handles": ["6EE95", "80B46"], "fact_refs": [FACT_BPB01]},
            {"drawing_id": "6D8D4", "handles": ["81432"], "object_refs": [OBJ_BPB01]},
        ]
        self.assertEqual(
            finding_id_for(PROJECT_REF, ENTRY_ID, "t", with_handles, "q"),
            legacy_finding_id(PROJECT_REF, ENTRY_ID, "t", with_handles, "q"),
        )
        handle_less = [*with_handles, {"drawing_id": "239FD", "handles": [], "fact_refs": [FACT_PANEL]}]
        self.assertNotEqual(
            finding_id_for(PROJECT_REF, ENTRY_ID, "t", handle_less, "q"),
            legacy_finding_id(PROJECT_REF, ENTRY_ID, "t", handle_less, "q"),
        )

    def test_duplicate_in_one_call_is_rejected_not_overwritten(self) -> None:
        row = finding([{"drawing_id": "05/33", "fact_refs": [FACT_BPB01]}])
        result = self.record_ok(row, dict(row, reason="另一种理由"))
        recorded, rejected = result["data"]["recorded"], result["data"]["rejected"]
        self.assertEqual([item["revision"] for item in recorded], [1])
        self.assertEqual([(item["index"], item["reason"]) for item in rejected], [(1, "duplicate_in_call")])
        self.assertIn("findings[0]", rejected[0]["detail"])
        self.assertIn(recorded[0]["finding_id"], rejected[0]["detail"])
        self.assertEqual(len(self.store.revisions()), 1)
        self.assertEqual(self.store.get(recorded[0]["finding_id"])["reason"], row["reason"])
        self.assertTrue(any("#1 duplicate_in_call" in note for note in result["warnings"]))
        self.assertEqual(self.record_ok(row)["data"]["recorded"][0]["revision"], 2)

    def test_object_refs_and_components_are_persisted(self) -> None:
        result = self.record_ok(finding([
            {"drawing_id": "05/33", "object_refs": [OBJ_BPB01]},
            {"drawing_id": "08/33", "fact_refs": [FACT_KZ1]},
            {"drawing_id": "19/33", "fact_refs": [FACT_PANEL]},
            {"drawing_id": "06/33", "fact_refs": [LEGACY_HANDLE]},
        ]), record=self.make_record(view_service=fake_views()))
        bpb01, kz1, panel, legacy = self.stored_evidence(result)
        self.assertEqual((bpb01["object_refs"], bpb01["fact_refs"]), ([OBJ_BPB01], [FACT_BPB01]))
        self.assertEqual(bpb01["components"], [{"ref": OBJ_BPB01, "label": "筏板 BPB01"}])
        self.assertEqual(kz1["components"], [{"ref": FACT_KZ1, "label": "柱 KZ-1"}])
        self.assertEqual(panel["components"], [{"ref": FACT_PANEL, "label": "板区格"}])
        self.assertEqual(legacy["components"], [{"ref": LEGACY_HANDLE, "label": "图纸说明 混凝土强度等级"}])
        self.assertEqual(kz1["object_refs"], [])


class ListCapTests(ComponentFixture):
    """m1 / m4 and nits 4, 6: input lists cut to 12, echoed lists capped per row and per call."""

    @staticmethod
    def bad_item(drawing: str, tag: str, count: int) -> dict:
        return {"drawing_id": drawing, "handles": [f"X{tag}{k:02d}" for k in range(count)]}

    def test_recorded_rows_list_at_most_20_and_say_how_many_more(self) -> None:
        result = self.record_ok(finding([
            {"drawing_id": "05/33", "fact_refs": [FACT_BPB01]},
            self.bad_item("05/33", "a", 12), self.bad_item("05/33", "b", 12), self.bad_item("05/33", "c", 12),
        ]))
        recorded = result["data"]["recorded"][0]
        self.assertEqual(len(recorded["unresolved_refs"]), UNRESOLVED_REFS_MAX)
        self.assertEqual(recorded["unresolved_count"], 36)
        self.assertEqual(recorded["unresolved_handles"], [row["ref"] for row in recorded["unresolved_refs"]])
        self.assertEqual(recorded["unlisted"], "unresolved_refs 另有 16 条未列出。")
        warning = next(note for note in result["warnings"] if "未解析出图框" in note)
        self.assertIn("（列出 20 条，另有 16 条未列出）", warning)

    def test_rejected_rows_are_capped_the_same_way_and_go_first(self) -> None:
        bad = finding([self.bad_item("05/33", "a", 12), self.bad_item("05/33", "b", 12)], title="全是坏引用")
        kept = finding([
            {"drawing_id": "05/33", "fact_refs": [FACT_BPB01]},
            self.bad_item("06/33", "c", 12), self.bad_item("06/33", "d", 12),
        ])
        extra = finding([
            {"drawing_id": "06/33", "fact_refs": [FACT_BPB01]}, self.bad_item("06/33", "e", 3),
        ], title="另一条")
        result = self.record_ok(bad, kept, extra)
        rejected = result["data"]["rejected"][0]
        self.assertEqual(len(rejected["unresolved_refs"]), UNRESOLVED_REFS_MAX)
        self.assertEqual(rejected["unresolved_handles"], [row["ref"] for row in rejected["unresolved_refs"]])
        self.assertEqual((rejected["unresolved_count"], rejected["unlisted"]), (24, "unresolved_refs 另有 4 条未列出。"))
        first, second = result["data"]["recorded"]
        self.assertEqual(len(first["unresolved_refs"]), UNRESOLVED_REFS_PER_CALL - UNRESOLVED_REFS_MAX)
        self.assertEqual((second["unresolved_refs"], second["unresolved_handles"]), ([], []))
        self.assertEqual((second["unresolved_count"], second["unlisted"]), (3, "unresolved_refs 另有 3 条未列出。"))

    def test_worst_case_call_stays_inside_the_inline_budget(self) -> None:
        def long(prefix: str, *parts: int) -> str:
            return (prefix + "".join(f"{part:02d}" for part in parts)).ljust(MAX_REF_CHARS, "x")

        def call(valid: bool) -> list[dict]:
            findings = []
            for i in range(20):
                evidence = [{"drawing_id": "05/33", "fact_refs": [FACT_BPB01]}] if valid else []
                for j in range(6 - len(evidence)):
                    evidence.append({
                        "drawing_id": "06/33",
                        "handles": [long("H", i, j, k) for k in range(13)],
                        "fact_refs": [long("ground.slab-panel:", i, j, k) for k in range(13)],
                        "object_refs": [long("canonical:column:", i, j, k) for k in range(13)],
                        "note": "坏引用" * 40,
                    })
                findings.append(finding(evidence, title=f"问题 {i:02d}：" + "筏板厚度与图纸核对" * 6))
            return findings

        record = self.make_record(view_service=fake_views())
        recorded = record({"inbox_entry_id": ENTRY_ID, "findings": call(True)}, tool_context())
        self.assertEqual(recorded["status"], "ok")
        self.assertEqual(len(recorded["data"]["recorded"]), 20)
        self.assertEqual(sum(row["unresolved_count"] for row in recorded["data"]["recorded"]), 20 * 5 * 39)
        self.assertEqual(sum(len(row["unresolved_refs"]) for row in recorded["data"]["recorded"]), UNRESOLVED_REFS_PER_CALL)
        self.assertLess(host_rendered_bytes(recorded), INLINE_BUDGET)
        rejected = record({"inbox_entry_id": ENTRY_ID, "findings": call(False)}, tool_context())
        self.assertEqual(rejected["status"], "error")
        self.assertEqual(len(rejected["data"]["rejected"]), 20)
        self.assertLess(host_rendered_bytes(rejected), INLINE_BUDGET)

    def test_every_ref_list_is_cut_to_12_after_dedupe(self) -> None:
        missing = [f"ground.slab-panel:{k:032d}@1" for k in range(12)]
        result = self.record_ok(finding([
            {"drawing_id": "05/33", "handles": [*(f"F{k:03d}" for k in range(12)), "6EE95"],
             "fact_refs": [*missing, FACT_BPB01]},
            {"drawing_id": "06/33", "handles": ["81432", "81432", *(f"G{k:03d}" for k in range(11))]},
        ]))
        warning = next(note for note in result["warnings"] if note.startswith("引用列表超过 12 个"))
        self.assertIn("findings[0].evidence[0].handles 有 13 个", warning)
        self.assertIn("findings[0].evidence[0].fact_refs 有 13 个", warning)
        self.assertNotIn("evidence[1]", warning)
        self.assertIn("其余 2 个引用未解析", warning)
        recorded = result["data"]["recorded"][0]
        self.assertEqual(recorded["resolved_handles"], ["81432"])
        self.assertEqual(recorded["unresolved_count"], 12 + 12 + 2 + 11)

    def test_cut_refs_are_named_one_by_one(self) -> None:
        result = self.record_ok(finding([
            {"drawing_id": "05/33", "handles": [f"F{k:03d}" for k in range(13)], "fact_refs": [FACT_BPB01]},
        ]))
        rows = result["data"]["recorded"][0]["unresolved_refs"]
        self.assertEqual(len(rows), 13)
        self.assertEqual(rows[-1], {"ref": "F012", "drawing_id": "6DC25", "reason": "ref_over_list_cap"})
        self.assertEqual({row["reason"] for row in rows[:-1]}, {"handle_not_on_drawing"})
        warning = next(note for note in result["warnings"] if note.startswith("部分 handle"))
        self.assertIn("超出该列表的解析个数上限，未解析 1 个", warning)

    def test_cut_refs_of_an_unknown_drawing_keep_their_own_reason(self) -> None:
        result = self.record_ok(finding([
            {"drawing_id": "05/33", "fact_refs": [FACT_BPB01]},
            {"drawing_id": "99/33", "handles": [f"F{k:03d}" for k in range(13)]},
        ]))
        rows = result["data"]["recorded"][0]["unresolved_refs"]
        self.assertEqual([row["reason"] for row in rows], ["unknown_drawing"] * 12 + ["ref_over_list_cap"])
        self.assertEqual(rows[-1]["drawing_id"], "99/33")

    def test_refs_over_200_characters_are_dropped_with_a_reason(self) -> None:
        exact = "ground.slab-panel:" + "e" * (MAX_REF_CHARS - len("ground.slab-panel:") - 2) + "@1"
        over = exact + "0"
        self.assertEqual((len(exact), len(over)), (MAX_REF_CHARS, MAX_REF_CHARS + 1))
        result = self.record_ok(finding([{
            "drawing_id": "05/33", "fact_refs": [FACT_BPB01, exact, over], "handles": ["A" * 201],
            "object_refs": ["canonical:column:" + "y" * 200],
        }]), record=self.make_record(view_service=fake_views()))
        rows = [(row["ref"], row["reason"]) for row in result["data"]["recorded"][0]["unresolved_refs"]]
        self.assertEqual(rows, [
            ("A" * 60 + "…", "ref_too_long"),
            (exact, "fact_not_found"),
            (over[:60] + "…", "ref_too_long"),
            (("canonical:column:" + "y" * 200)[:60] + "…", "ref_too_long"),
        ])

    def test_unresolved_rows_share_one_key_order(self) -> None:
        result = self.record_ok(finding([
            {"drawing_id": "99/33", "handles": ["6EE95"]},
            {"drawing_id": "08/33", "fact_refs": [FACT_BPB01]},
            {"drawing_id": "05/33", "fact_refs": [FACT_BPB01]},
        ]))
        rows = result["data"]["recorded"][0]["unresolved_refs"]
        self.assertEqual(
            [list(row) for row in rows],
            [["ref", "drawing_id", "reason"], ["ref", "drawing_id", "reason", "drawings"]],
        )

    def test_a_ref_is_reported_once_per_item(self) -> None:
        found = self.resolve("6DC25", handles=["FFFF", "ffff", "cad-entity:6DC25:FFFF"], fact_refs=[FACT_MISSING, FACT_MISSING])
        self.assertEqual(reasons(found), [("FFFF", "handle_not_on_drawing"), (FACT_MISSING, "fact_not_found")])


class RoutingAndHintTests(ComponentFixture):
    """m2, m3, m9."""

    def test_drawing_prefix_is_accepted(self) -> None:
        result = self.record_ok(finding([{"drawing_id": "drawing:6DC25", "fact_refs": [FACT_BPB01]}]))
        self.assertEqual(result["data"]["recorded"][0]["drawing_ids"][0], "6DC25")

    def test_fact_refs_written_as_object_refs_resolve_as_fact_refs(self) -> None:
        result = self.record_ok(finding([{"drawing_id": "05/33", "object_refs": [FACT_BPB01]}]))
        evidence = self.stored_evidence(result)[0]
        self.assertEqual((evidence["fact_refs"], evidence["object_refs"]), ([FACT_BPB01], []))
        self.assertEqual(evidence["boxes"], [RAFT_ON_6DC25])
        self.assertTrue(any(note.startswith("object_refs 里有 1 个图纸事实引用，已按 fact_refs 解析")
                            for note in result["warnings"]), result["warnings"])
        self.assertEqual(result["data"]["recorded"][0]["unresolved_refs"], [])

    def test_fact_ref_without_revision(self) -> None:
        bare = FACT_BPB01.rsplit("@", 1)[0]
        self.assertEqual(reasons(self.resolve("6DC25", fact_refs=[bare])), [(bare, "fact_ref_without_revision")])

    def test_recovery_hint_names_the_ref_sources(self) -> None:
        result = self.record_findings(finding([{"drawing_id": "05/33", "fact_refs": [FACT_MISSING]}]))
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["error"]["recovery_hint"], RECOVERY_HINT)
        for needle in ("plan.read", "ui.selection.resolve", "preview.fact_ref", "extract.slab_extractor", "drawings"):
            self.assertIn(needle, RECOVERY_HINT)
        self.assertEqual(result["error"]["details"], {"rejected_count": 1, "withdraw_unknown": []})


class ComponentLabelTests(ComponentFixture):
    """m5: box-only evidence shows what was boxed, named by the server."""

    def test_box_only_item_in_the_card_and_http_row(self) -> None:
        result = self.record_ok(finding([{"drawing_id": "19/33", "fact_refs": [FACT_PANEL]}],
                                        title="板厚核对", plan_anchor={"quote": "标高7.750m处现浇板厚120mm"}))
        record = self.store.get(result["data"]["recorded"][0]["finding_id"])
        evidence = finding_card(record, drawing_catalog(self.outputs))["evidence"][0]
        self.assertEqual(
            {key: evidence[key] for key in ("handles", "fact_refs", "object_refs", "components", "box_count", "drawing_number")},
            {"handles": [], "fact_refs": [FACT_PANEL], "object_refs": [], "components": ["板区格"],
             "box_count": 1, "drawing_number": "19/33"},
        )
        row = finding_http_row(record, drawing_id="239FD")["evidence"][0]
        self.assertEqual(row["components"], [{"ref": FACT_PANEL, "label": "板区格"}])
        self.assertEqual(row["boxes"], [PANEL_BBOX])

    def test_records_without_components_still_render(self) -> None:
        old = {"finding_id": "rf-000000000000", "evidence": [
            {"drawing_id": "6DC25", "handles": ["6EE95"], "note": None, "boxes": [BPB01_MARK]},
        ]}
        card = finding_card(old, drawing_catalog(self.outputs))["evidence"][0]
        self.assertEqual((card["components"], card["fact_refs"], card["box_count"]), ([], [], 1))
        self.assertEqual(finding_http_row(old)["evidence"][0]["components"], [])

    def test_labels_come_from_the_fact(self) -> None:
        self.assertEqual(component_label("column_instance", {"mark": {"value": "KZ-1"}}), "柱 KZ-1")
        self.assertEqual(component_label("slab_instance", {"mark": "BPB01", "slab_kind": "raft"}), "筏板 BPB01")
        self.assertEqual(component_label("slab_panel", {"mark": None}), "板区格")
        self.assertEqual(component_label("schedule_row", {"mark": "KZ-1"}), "柱表 KZ-1")
        self.assertEqual(component_label("cad_geometry_profile", {"compiler_object_type": "BeamInstance"}), "梁")
        self.assertEqual(component_label("structure_extraction_candidate", {}), "图纸说明")


class PrecedenceTests(ComponentFixture):
    """Mutants M01, M02, M09, M10, M19, M24 from the round-1 review."""

    def test_own_display_bbox_wins_over_the_own_drawing_occurrence(self) -> None:
        record = bpb01_fact()
        record["value"]["source"]["display_bbox"] = [43500.0, 149230.0, 43600.0, 149300.0]
        self.index.records[FACT_BPB01] = record
        found = self.resolve("6DC25", fact_refs=[FACT_BPB01])
        self.assertEqual([box_list(box) for box in found.boxes], [[43500.0, 149230.0, 43600.0, 149300.0]])

    def test_occurrence_box_wins_over_its_outline_handles(self) -> None:
        record = bpb01_fact()
        record["value"]["occurrences"][1]["bbox"] = [44620.0, 149390.0, 45130.0, 149650.0]
        self.index.records[FACT_BPB01] = record
        found = self.resolve("6D8D4", fact_refs=[FACT_BPB01])
        self.assertEqual([box_list(box) for box in found.boxes], [[44620.0, 149390.0, 45130.0, 149650.0]])

    def test_geometry_without_sheet_handles_is_never_boxed_by_its_bbox(self) -> None:
        bare = building_geometry_fact(FACT_BEAM_BARE, [])
        bare["value"]["bbox"] = [41000.0, 145000.0, 41100.0, 145100.0]
        self.index.records[FACT_BEAM_BARE] = bare
        lost = building_geometry_fact(FACT_BEAM_SHEET_FREE, ["DEAD1", "DEAD2"])
        lost["value"]["bbox"] = [41000.0, 145000.0, 41100.0, 145100.0]
        self.index.records[FACT_BEAM_SHEET_FREE] = lost
        found = self.resolve(
            "239FD", fact_refs=[FACT_BEAM_BARE], object_refs=[OBJ_BEAM_BARE, OBJ_BEAM], view_service=fake_views(),
        )
        self.assertEqual(found.boxes, ())
        self.assertEqual({item.ref: (item.reason, item.drawings) for item in found.unresolved}, {
            FACT_BEAM_BARE: ("geometry_not_sheet_coordinates", ()),
            OBJ_BEAM_BARE: ("geometry_not_sheet_coordinates", ()),
            OBJ_BEAM: ("object_not_on_drawing", ()),
        })

    def test_occurrence_drawing_ref_alias_with_prefix(self) -> None:
        record = bpb01_fact()
        occurrence = record["value"]["occurrences"][1]
        occurrence["drawing_ref"] = "drawing:" + occurrence.pop("drawing_id")
        self.index.records[FACT_BPB01] = record
        found = self.resolve("6D8D4", fact_refs=[FACT_BPB01])
        self.assertEqual([box_list(box) for box in found.boxes], [RAFT_ON_6D8D4])

    def test_source_handle_and_bbox_are_never_used_on_an_occurrence_drawing(self) -> None:
        record = bpb01_fact(display_bbox=None)
        record["value"]["occurrences"][1] = {"drawing_id": "6D8D4", "bbox": [1.0, 1.0, 2.0, 2.0]}
        record["value"]["source"].update(handle="6B8DC", bbox=[44700.0, 149400.0, 44800.0, 149500.0])
        self.index.records[FACT_BPB01] = record
        found = self.resolve("6D8D4", fact_refs=[FACT_BPB01])
        self.assertEqual(found.boxes, ())
        self.assertEqual(reasons(found), [(FACT_BPB01, "no_box_on_drawing")])


class CountingIndex(FakeGroundIndex):
    def __init__(self, records: list[dict]) -> None:
        super().__init__(records)
        self.calls: list[list[str]] = []

    def get_many(self, record_ids):
        self.calls.append(list(record_ids))
        return super().get_many(record_ids)


class PerCallLookupTests(ComponentFixture):
    """m6: one Ground lookup per call however many items cite the same refs."""

    def test_fact_refs_are_fetched_once_per_call(self) -> None:
        index = CountingIndex(ground_records())
        record = self.make_record(index=index, view_service=fake_views())
        evidence = [
            {"drawing_id": drawing, "fact_refs": [FACT_BPB01, FACT_KZ1, FACT_MISSING], "object_refs": [OBJ_KZ1]}
            for drawing in ("05/33", "06/33", "08/33")
        ]
        self.record_ok(finding(evidence), record=record)
        self.assertEqual(len(index.calls), 1, index.calls)
        self.assertEqual(sorted(index.calls[0]), sorted({FACT_BPB01, FACT_KZ1, FACT_MISSING}))


class BridgeFactRefTests(ComponentFixture):
    """Bridge path: unknown fact refs are reported per ref, padded ones trimmed, object refs reach the Ledger."""

    def invoke(self, arguments: dict, capability_id: str = RECORD_ID) -> dict:
        from cdm_ir.vnext.desktop_bridge.tool_invoke import InvokeRepeatGuard, invoke_capability
        from cdm_ir.vnext.ports import build_capability_registry

        registry = build_capability_registry(
            self.index, plan_inbox=self.inbox, compiler_outputs_dir=self.outputs, findings_store=self.store,
            view_service=fake_views(), view_scope=RecordScope(project_ref=PROJECT_REF),
        )
        marker = self.root / "ground-index.sqlite"
        marker.touch()
        runtime = SimpleNamespace(
            layout=SimpleNamespace(ground_index=marker),
            ground_index=lambda: self.index,
            capability_registry=lambda: registry,
            ground=None,
            workspace=None,
        )
        session = SimpleNamespace(
            session_id="s1", project_id=PROJECT_ID, turns=[], skill_ids=[], project_ref=PROJECT_REF,
            drawing_id=None, sheet_ref=None, disciplines=(), allowed_object_types=(),
        )
        hub = SimpleNamespace(
            get=lambda _session_id: session,
            runtime=lambda _project_id: runtime,
            display=SimpleNamespace(port=lambda: None),
        )
        body = {"capability_id": capability_id, "session_id": "s1", "arguments": arguments}
        return invoke_capability(hub, body, repeat_guard=InvokeRepeatGuard())["value"]

    def test_unknown_fact_ref_is_dropped_per_ref(self) -> None:
        value = self.invoke({"inbox_entry_id": ENTRY_ID, "findings": [finding([
            {"drawing_id": "05/33", "fact_refs": [FACT_BPB01, FACT_MISSING]},
        ])]})
        self.assertEqual(value["status"], "ok", value)
        self.assertEqual(
            [(row["ref"], row["reason"]) for row in value["data"]["recorded"][0]["unresolved_refs"]],
            [(FACT_MISSING, "fact_not_found")],
        )

    def test_padded_fact_refs_are_trimmed_before_the_lookup(self) -> None:
        value = self.invoke({"inbox_entry_id": ENTRY_ID, "findings": [finding([
            {"drawing_id": "05/33", "fact_refs": [FACT_BPB01 + " ", " " + FACT_MISSING + "\t"]},
        ])]})
        self.assertEqual(value["status"], "ok", value)
        recorded = value["data"]["recorded"][0]
        self.assertEqual(
            [(row["ref"], row["reason"]) for row in recorded["unresolved_refs"]],
            [(FACT_MISSING, "fact_not_found")],
        )
        self.assertEqual(self.stored_evidence(value)[0]["fact_refs"], [FACT_BPB01])
        self.assertEqual(self.stored_evidence(value)[0]["boxes"], [RAFT_ON_6DC25])

    def test_other_tools_keep_the_whole_call_check(self) -> None:
        from cdm_ir.vnext.desktop_bridge.tool_invoke import PER_REF_FACT_CHECK_CAPABILITIES

        self.assertEqual(
            PER_REF_FACT_CHECK_CAPABILITIES,
            frozenset({RECORD_ID, "extract.column_extractor", "extract.slab_extractor", "assist.resolve"}),
        )
        value = self.invoke({"fact_refs": [FACT_MISSING]}, capability_id="ground.query")
        self.assertEqual(value["error"]["code"], "not_found", value)

    def test_object_refs_resolve_through_the_bridge(self) -> None:
        value = self.invoke({"inbox_entry_id": ENTRY_ID, "findings": [finding([
            {"drawing_id": "05/33", "object_refs": [OBJ_BPB01]},
        ])]})
        self.assertEqual(value["status"], "ok", value)
        self.assertEqual(value["data"]["recorded"][0]["resolved_object_refs"], [OBJ_BPB01])
        self.assertEqual(self.stored_evidence(value)[0]["boxes"], [RAFT_ON_6DC25])


AXIS_SOURCE = fact_ref("axis-source", "1")
AXIS_MEMBER = fact_ref("axis-member", "2")
AXIS_GRID = fact_ref("axis-grid", "3")
ANNOTATION = fact_ref("annotation-group", "4")
PINGFA = fact_ref("pingfa-mark", "5")
INDEX_LINK = fact_ref("index-link", "6")
SCHEDULE_ROW = fact_ref("schedule-row", "7")
SCHEDULE_ROW_P1 = fact_ref("schedule-row", "8")
FRAME_239FD = SHEETS["239FD"][2]
SHEET_WIDE = list(FRAME_239FD)
AXIS_LINE = [40700.0, 144700.0, 40700.0, 145400.0]
ANNOTATION_TEXT = [40800.0, 144800.0, 40812.6, 144803.0]
PINGFA_TEXT = [40900.0, 144900.0, 40912.6, 144903.0]
BUBBLE = [38100.0, 148100.0, 38108.0, 148108.0]
ROW_MARK = [38200.0, 148200.0, 38220.0, 148206.0]
ROW_CELL = [38221.0, 148200.0, 38240.0, 148206.0]
SOURCE_RECORD = "source-record:libredwg:1a1e1fdc3095ec34:"


def hit_facts() -> list[dict]:
    """ui.selection.resolve ground_fact hits, in the shapes the live extractors write."""

    return [
        ground_fact(AXIS_SOURCE, "axis_source", None, {
            "label": "1", "family": "numeric", "bbox": AXIS_LINE, "drawing_id": "239FD",
            "cad_entity": "cad-entity:239FD:5A001", "handle": "5A001", "compiler_ref": SOURCE_RECORD + "5A001",
        }),
        ground_fact(AXIS_MEMBER, "axis_member", None, {
            "label": "1", "family": "numeric", "bbox": SHEET_WIDE, "source_refs": [AXIS_SOURCE],
            "cad_entity": "cad-entity:239FD:5A001", "drawing_id": "239FD",
        }),
        ground_fact(AXIS_GRID, "axis_grid", None, {
            "labels": ["1", "A"], "count": 2, "bbox": SHEET_WIDE,
            "members": [{"label": "1", "source_refs": [AXIS_SOURCE]}],
        }),
        ground_fact(ANNOTATION, "annotation_group", None, {
            "annotation_id": "annotation:239fd:0", "drawing_id": "239FD", "value": "C8@180",
            "kind": "rebar_note", "bbox": [40000.0, 144000.0, 40010.0, 144010.0],
            "cad_entity": "cad-entity:239FD:5A002", "source_ref": SOURCE_RECORD + "5A002",
        }),
        ground_fact(PINGFA, "pingfa_mark", None, {
            "state": "unresolved", "mark": None, "source_text": "φ8@200", "drawing_id": "239FD",
            "cad_entity": "cad-entity:239FD:1F/5A003",
        }),
        ground_fact(INDEX_LINK, "index_link", "239FD", {
            "bubble_id": "index-bubble:0", "mark": "3", "source_drawing": "57C41",
            "occurrence_id": "occurrence:1F/5A004",
            "evidence_refs": [SOURCE_RECORD + "5A004", SOURCE_RECORD + "5A005"],
            "cad_entity": "cad-entity:57C41:5A004", "status": "unresolved",
        }),
        ground_fact(SCHEDULE_ROW, "schedule_row", "57C41", {
            "kind": "column_schedule_row", "drawing_id": "57C41", "formal_number": "08/33", "mark": "KZ-2",
            "evidence_refs": ["cad-entity:57C41:5A0A1", "cad-entity:57C41:5A0A2"],
            "cad_entity": "cad-entity:57C41:5A0A2", "handles": ["5A0A1", "5A0A2"],
            "source": source("57C41", "5A0A1", ROW_MARK),
        }),
        ground_fact(SCHEDULE_ROW_P1, "schedule_row", "239FD", {
            "mark": "KZ-3", "state": "parsed", "drawing_id": "57C41", "cad_entity": "cad-entity:57C41:5A0A2",
            "evidence_refs": ["cad-entity:57C41:5A0A1", "cad-entity:57C41:5A0A2"],
        }),
    ]


class GroundFactHitTests(ComponentFixture):
    """N1: each ground_fact hit kind of ui.selection.resolve is boxed through its own handles only."""

    def setUp(self) -> None:
        super().setUp()
        add_entities(self.outputs, "239FD", [
            {"handle": "5A001", "bbox": AXIS_LINE, "occurrence_id": "occurrence:1F/5A001"},
            {"handle": "5A002", "bbox": ANNOTATION_TEXT},
            {"handle": "5A003", "bbox": PINGFA_TEXT, "occurrence_id": "occurrence:1F/5A003"},
        ])
        add_entities(self.outputs, "57C41", [
            {"handle": "5A004", "bbox": BUBBLE},
            {"handle": "5A005", "bbox": [38102.0, 148102.0, 38106.0, 148106.0]},
            {"handle": "5A0A1", "bbox": ROW_MARK},
            {"handle": "5A0A2", "bbox": ROW_CELL},
        ])
        for record in hit_facts():
            self.index.records[record["record_id"]] = record

    def test_each_hit_kind_draws_its_own_entity(self) -> None:
        cases = [
            (AXIS_SOURCE, "239FD", [AXIS_LINE], "轴线 1"),
            (AXIS_MEMBER, "239FD", [AXIS_LINE], "轴线 1"),
            (ANNOTATION, "239FD", [ANNOTATION_TEXT], "标注 C8@180"),
            (PINGFA, "239FD", [PINGFA_TEXT], "平法标注 φ8@200"),
            (INDEX_LINK, "57C41", [BUBBLE], "索引符号 3"),
            (SCHEDULE_ROW, "57C41", [ROW_MARK], "柱表 KZ-2"),
            (SCHEDULE_ROW_P1, "57C41", [[ROW_MARK[0], ROW_MARK[1], ROW_CELL[2], ROW_CELL[3]]], "柱表 KZ-3"),
        ]
        for ref, drawing, boxes, label in cases:
            with self.subTest(ref=ref):
                found = self.resolve(drawing, fact_refs=[ref])
                self.assertEqual(found.unresolved, ())
                self.assertEqual([rounded(box) for box in found.boxes], [rounded(box) for box in boxes])
                self.assertEqual([item.label for item in found.components], [label])

    def test_whole_grid_is_not_boxed_and_only_that_ref_is_dropped(self) -> None:
        found = self.resolve("239FD", fact_refs=[AXIS_GRID, AXIS_SOURCE])
        self.assertEqual(reasons(found), [(AXIS_GRID, "fact_kind_not_boxed")])
        self.assertEqual([box_list(box) for box in found.boxes], [AXIS_LINE])

    def test_hit_kinds_draw_only_on_the_drawing_of_their_entity(self) -> None:
        on_scope_sheet = self.resolve("239FD", fact_refs=[INDEX_LINK, SCHEDULE_ROW_P1])
        self.assertEqual(on_scope_sheet.boxes, ())
        self.assertEqual(
            [(item.ref, item.reason, item.drawings) for item in on_scope_sheet.unresolved],
            [(INDEX_LINK, "fact_not_on_drawing", ("57C41",)), (SCHEDULE_ROW_P1, "fact_not_on_drawing", ("57C41",))],
        )
        elsewhere = self.resolve("57C41", fact_refs=[AXIS_SOURCE])
        self.assertEqual(
            [(item.ref, item.reason, item.drawings) for item in elsewhere.unresolved],
            [(AXIS_SOURCE, "fact_not_on_drawing", ("239FD",))],
        )

    def test_the_bbox_a_hit_carries_is_never_drawn(self) -> None:
        self.index.records[ANNOTATION]["value"]["cad_entity"] = "cad-entity:239FD:5AFFF"
        self.index.records[AXIS_MEMBER]["value"]["cad_entity"] = "cad-entity:239FD:5AFFE"
        self.index.records[ANNOTATION]["value"]["bbox"] = ANNOTATION_TEXT
        found = self.resolve("239FD", fact_refs=[ANNOTATION, AXIS_MEMBER])
        self.assertEqual(found.boxes, ())
        self.assertEqual(reasons(found), [(ANNOTATION, "no_box_on_drawing"), (AXIS_MEMBER, "no_box_on_drawing")])

    def test_nested_handle_in_two_occurrences_is_ambiguous(self) -> None:
        add_entities(self.outputs, "239FD", [
            {"handle": "5A003", "bbox": [41000.0, 144900.0, 41012.6, 144903.0], "occurrence_id": "occurrence:1F/2A/5A003"},
        ])
        self.assertEqual(reasons(self.resolve("239FD", fact_refs=[PINGFA])), [(PINGFA, "handle_ambiguous_on_drawing")])

    def test_entities_named_on_another_drawing_are_skipped(self) -> None:
        self.index.records[PINGFA]["value"]["cad_entities"] = ["cad-entity:57C41:5A002", "cad-entity:239FD:5A001"]
        found = self.resolve("239FD", fact_refs=[PINGFA])
        self.assertEqual(sorted(box_list(box) for box in found.boxes), sorted([PINGFA_TEXT, AXIS_LINE]))

    def test_plain_nested_refs_use_their_leaf_handle(self) -> None:
        value = self.index.records[PINGFA]["value"]
        del value["cad_entity"]
        value["handles"] = ["1F/5A003"]
        self.assertEqual([box_list(box) for box in self.resolve("239FD", fact_refs=[PINGFA]).boxes], [PINGFA_TEXT])

    def test_hits_through_the_record_tool(self) -> None:
        result = self.record_ok(finding([
            {"drawing_id": "19/33", "fact_refs": [AXIS_SOURCE, ANNOTATION, AXIS_GRID]},
            {"drawing_id": "08/33", "fact_refs": [INDEX_LINK]},
        ], title="轴线与标注核对", plan_anchor={"quote": "基础筏板BPB01属大体积混凝土"}))
        recorded = result["data"]["recorded"][0]
        self.assertEqual(recorded["unresolved_refs"], [
            {"ref": AXIS_GRID, "drawing_id": "239FD", "reason": "fact_kind_not_boxed"},
        ])
        stored = self.stored_evidence(result)
        self.assertEqual(stored[0]["fact_refs"], [AXIS_SOURCE, ANNOTATION])
        self.assertEqual([row["label"] for row in stored[0]["components"]], ["轴线 1", "标注 C8@180"])
        self.assertEqual(stored[1]["boxes"], [BUBBLE])


class RevisionIndex(FakeGroundIndex):
    """``FakeGroundIndex`` with ``latest_record_ids``, counting the lookups."""

    def __init__(self, records: list[dict]) -> None:
        super().__init__(records)
        self.latest_calls: list[list[str]] = []

    def latest_record_ids(self, stable_keys):
        keys = list(stable_keys)
        self.latest_calls.append(keys)
        best: dict[str, dict] = {}
        for row in self.records.values():
            key = row["stable_key"]
            if key in keys and (key not in best or row["revision"] > best[key]["revision"]):
                best[key] = row
        return {key: row["record_id"] for key, row in best.items()}


def next_revision(record: dict, **value) -> dict:
    newer = json.loads(json.dumps(record))
    newer["revision"] = record["revision"] + 1
    newer["record_id"] = f"{record['stable_key']}@{newer['revision']}"
    newer["value"].update(value)
    return newer


class RevisionTests(ComponentFixture):
    """N2: a cited revision is judged by the latest revision of its stable key."""

    def setUp(self) -> None:
        super().setUp()
        self.index = RevisionIndex(ground_records())
        self.record = self.make_record()

    def add(self, record: dict) -> str:
        self.index.records[record["record_id"]] = record
        return record["record_id"]

    def test_moved_latest_revision_refuses_the_old_one_and_names_it(self) -> None:
        moved = self.index.records[FACT_PANEL]["value"]["source"] | {"display_bbox": [41700.0, 144950.0, 41720.0, 144970.0]}
        newer = self.add(next_revision(self.index.records[FACT_PANEL], source=moved))
        found = self.resolve("239FD", fact_refs=[FACT_PANEL])
        self.assertEqual(found.boxes, ())
        self.assertEqual(
            [(item.ref, item.reason, item.current_ref) for item in found.unresolved],
            [(FACT_PANEL, "fact_superseded", newer)],
        )
        self.assertEqual([box_list(box) for box in self.resolve("239FD", fact_refs=[newer]).boxes],
                         [[41700.0, 144950.0, 41720.0, 144970.0]])

    def test_same_placement_keeps_drawing_the_cited_revision(self) -> None:
        self.add(next_revision(self.index.records[FACT_PANEL], thickness_mm={"value": 130}, handles=["6B9D", "247C1"]))
        found = self.resolve("239FD", fact_refs=[FACT_PANEL])
        self.assertEqual(found.unresolved, ())
        self.assertEqual([box_list(box) for box in found.boxes], [PANEL_BBOX])

    def test_moved_handle_of_a_hit_kind_is_superseded(self) -> None:
        for record in hit_facts():
            self.index.records[record["record_id"]] = record
        add_entities(self.outputs, "239FD", [{"handle": "5A002", "bbox": ANNOTATION_TEXT}])
        newer = self.add(next_revision(self.index.records[ANNOTATION], cad_entity="cad-entity:239FD:5A00F"))
        self.assertEqual(
            [(item.reason, item.current_ref) for item in self.resolve("239FD", fact_refs=[ANNOTATION]).unresolved],
            [("fact_superseded", newer)],
        )

    def test_withdrawn_latest_revision_on_the_live_candidate_shape(self) -> None:
        self.add(next_revision(self.index.records[LEGACY_HANDLE], publication_status="withdrawn"))
        self.assertEqual(reasons(self.resolve("6D8D4", fact_refs=[LEGACY_HANDLE])), [(LEGACY_HANDLE, "fact_withdrawn")])

    def test_withdrawn_citation_on_the_live_candidate_shape(self) -> None:
        self.index.records[LEGACY_HANDLE]["value"]["publication_status"] = "withdrawn"
        self.assertNotIn("publication_status", self.index.records[LEGACY_HANDLE]["value"]["candidate"])
        self.assertEqual(reasons(self.resolve("6D8D4", fact_refs=[LEGACY_HANDLE])), [(LEGACY_HANDLE, "fact_withdrawn")])

    def test_latest_revision_no_longer_drawable(self) -> None:
        newer = next_revision(self.index.records[FACT_KZ1])
        newer["origin"] = "llm"
        newer_ref = self.add(newer)
        found = self.resolve("57C41", fact_refs=[FACT_KZ1])
        self.assertEqual([(item.reason, item.current_ref) for item in found.unresolved], [("fact_superseded", newer_ref)])

    def test_one_lookup_per_call_for_all_keys(self) -> None:
        self.resolve("239FD", fact_refs=[FACT_PANEL, FACT_PANEL_EDGE, FACT_PANEL_PLAIN])
        self.assertEqual(len(self.index.latest_calls), 1)
        self.assertEqual(sorted(self.index.latest_calls[0]), sorted(
            ref.rsplit("@", 1)[0] for ref in (FACT_PANEL, FACT_PANEL_EDGE, FACT_PANEL_PLAIN)
        ))

    def test_superseded_ref_through_the_tool_names_the_current_ref(self) -> None:
        moved = self.index.records[FACT_PANEL]["value"]["source"] | {"display_bbox": [41700.0, 144950.0, 41720.0, 144970.0]}
        newer = self.add(next_revision(self.index.records[FACT_PANEL], source=moved))
        result = self.record_ok(finding([
            {"drawing_id": "19/33", "fact_refs": [FACT_PANEL]},
            {"drawing_id": "05/33", "fact_refs": [FACT_BPB01]},
        ]))
        self.assertEqual(result["data"]["recorded"][0]["unresolved_refs"], [
            {"ref": FACT_PANEL, "drawing_id": "239FD", "reason": "fact_superseded", "current_ref": newer},
        ])

    def test_index_without_the_lookup_draws_the_cited_revision(self) -> None:
        plain = FakeGroundIndex(list(self.index.records.values()))
        moved = plain.records[FACT_PANEL]["value"]["source"] | {"display_bbox": [41700.0, 144950.0, 41720.0, 144970.0]}
        newer = next_revision(plain.records[FACT_PANEL], source=moved)
        plain.records[newer["record_id"]] = newer
        found = resolve_evidence_boxes(self.outputs, "239FD", fact_refs=[FACT_PANEL], index=plain)
        self.assertEqual([box_list(box) for box in found.boxes], [PANEL_BBOX])


class LatestRevisionIndexTests(unittest.TestCase):
    """``GroundIndex.latest_record_ids`` on a real index: right answer, one index search per key."""

    def setUp(self) -> None:
        from cdm_ir.ground import GroundFact, GroundStore
        from cdm_ir.ground.index import GroundIndex, build_ground_index
        from cdm_ir.kernel import RecordOrigin

        self._tmp = tempfile.TemporaryDirectory(prefix="cdm-ir-latest-revision-")
        root = Path(self._tmp.name)
        self.outputs = build_outputs(root)
        stream = root / "ground" / "facts.jsonl"
        store = GroundStore(stream)

        def panel(key: str, revision: int, box: list[float], supersedes: tuple[str, ...] = ()) -> str:
            record = panel_fact(f"{key}@{revision}", display_bbox=box)
            fact = GroundFact(
                stable_key=key, scope=RecordScope(project_ref=PROJECT_REF, drawing_ref="drawing:239FD"),
                fact_kind="slab_panel", value=record["value"], producer="extract.slab_extractor",
                producer_version="1.0.0", source_revision_hash="sha:test", origin=RecordOrigin.DETERMINISTIC,
                revision=revision, supersedes_refs=supersedes,
            )
            store.append(fact)
            return str(fact.to_record()["record_id"])

        self.moved_v1 = panel("ground.slab-panel:moved", 1, PANEL_BBOX)
        self.moved_v2 = panel("ground.slab-panel:moved", 2, [41700.0, 144950.0, 41720.0, 144970.0], (self.moved_v1,))
        self.kept = panel("ground.slab-panel:movedx", 1, PANEL_BBOX)
        build_ground_index(stream, root / "ground" / "index.sqlite")
        self.index = GroundIndex(root / "ground" / "index.sqlite")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_latest_record_id_per_key(self) -> None:
        self.assertEqual(
            self.index.latest_record_ids(["ground.slab-panel:moved", "ground.slab-panel:movedx", "ground.slab-panel:none", ""]),
            {"ground.slab-panel:moved": self.moved_v2, "ground.slab-panel:movedx": self.kept},
        )

    def test_each_key_is_an_index_search(self) -> None:
        statements: list[str] = []
        connect = self.index._connect

        def traced():
            connection = connect()
            connection.set_trace_callback(statements.append)
            return connection

        with mock.patch.object(self.index, "_connect", traced):
            self.index.latest_record_ids(["ground.slab-panel:moved"])
        selects = [text for text in statements if text.lstrip().upper().startswith("SELECT")]
        self.assertEqual(len(selects), 1)
        with contextlib.closing(connect()) as connection:
            plan = " ".join(str(row[-1]) for row in connection.execute("EXPLAIN QUERY PLAN " + selects[0]))
        self.assertIn("USING", plan)
        self.assertNotIn("SCAN facts", plan)

    def test_superseded_through_the_real_index(self) -> None:
        found = resolve_evidence_boxes(self.outputs, "239FD", fact_refs=[self.moved_v1, self.kept], index=self.index)
        self.assertEqual(
            [(item.ref, item.reason, item.current_ref) for item in found.unresolved],
            [(self.moved_v1, "fact_superseded", self.moved_v2)],
        )
        self.assertEqual([box_list(box) for box in found.boxes], [PANEL_BBOX])


class FindingIdRuleTests(unittest.TestCase):
    """N4: ids hash handles as before, and the stable key of fact and object refs."""

    def test_fact_and_object_refs_hash_without_their_revision(self) -> None:
        def ident(*refs: str) -> str:
            return finding_id_for(PROJECT_REF, ENTRY_ID, "标题", [{"drawing_id": "6DC25", "fact_refs": list(refs)}], "原文")

        stable = FACT_BPB01.rsplit("@", 1)[0]
        material = "|".join((PROJECT_REF, ENTRY_ID, "标题", f"6DC25:{stable}", "原文"))
        expected = "rf-" + hashlib.sha256(material.encode("utf-8")).hexdigest()[:12]
        self.assertEqual(ident(FACT_BPB01), expected)
        self.assertEqual(ident(stable + "@7"), expected)
        self.assertNotEqual(ident(FACT_KZ1), expected)
        objects = finding_id_for(PROJECT_REF, ENTRY_ID, "标题", [{"drawing_id": "6DC25", "object_refs": [OBJ_BPB01 + "@3"]}], "原文")
        self.assertEqual(objects, finding_id_for(
            PROJECT_REF, ENTRY_ID, "标题", [{"drawing_id": "6DC25", "object_refs": [OBJ_BPB01]}], "原文",
        ))
        self.assertNotEqual(objects, finding_id_for(
            PROJECT_REF, ENTRY_ID, "标题", [{"drawing_id": "6DC25", "object_refs": [OBJ_KZ1]}], "原文",
        ))

    def test_handle_citations_hash_exactly_as_before(self) -> None:
        evidence = [{"drawing_id": "6DC25", "handles": ["6EE95", "80B46"], "fact_refs": [FACT_BPB01]}]
        self.assertEqual(
            finding_id_for(PROJECT_REF, ENTRY_ID, "标题", evidence, "原文"),
            legacy_finding_id(PROJECT_REF, ENTRY_ID, "标题", evidence, "原文"),
        )


class LabelTests(unittest.TestCase):
    """N5 and the label caps: counts, property names, mark length, whitespace."""

    def test_repeated_components_are_counted(self) -> None:
        item = {"components": [
            {"ref": "a", "label": "梁段"}, {"ref": "b", "label": "柱 KZ-1"}, {"ref": "c", "label": "梁段"},
            *({"ref": f"d{k}", "label": "梁段"} for k in range(10)),
        ]}
        self.assertEqual(component_labels(item), ["梁段 ×12", "柱 KZ-1"])

    def test_a_note_without_a_mark_is_named_by_its_property(self) -> None:
        self.assertEqual(
            component_label("structure_extraction_candidate", {"property": "durability.impermeability_grade"}),
            "图纸说明 抗渗等级",
        )
        self.assertEqual(
            component_label("structure_fact_candidate", {"property": "foundation_elevation", "subject": {"object_mark": "BPB01"}}),
            "图纸说明 BPB01",
        )
        self.assertEqual(component_label("structure_extraction_candidate", {"property": "x.unknown"}), "图纸说明 x.unknown")

    def test_marks_are_cut_and_whitespace_collapsed(self) -> None:
        self.assertEqual(component_label("column_instance", {"mark": {"value": " KZ \n  -1 "}}), "柱 KZ -1")
        self.assertEqual(component_label("column_instance", {"mark": "K" * 16}), "柱 " + "K" * 16)
        self.assertEqual(component_label("column_instance", {"mark": "K" * 17}), "柱 " + "K" * 15 + "…")
        self.assertEqual(component_label("column_instance", {"mark": True}), "柱")
        self.assertEqual(
            evidence_components([{"ref": "a", "label": "长" * 45}]), [{"ref": "a", "label": "长" * 40}],
        )


class SheetFrameTests(ComponentFixture):
    """The frame cap (50% of the frame area), frameless sheets (N9) and the sheet catalogue (N6)."""

    def share(self, ratio: float) -> list[float]:
        x0, y0, x1, y1 = FRAME_239FD
        return [x0, y0, x0 + (x1 - x0) * ratio, y1]

    def box_only_panel(self, ref: str, display_bbox: list[float]) -> None:
        record = panel_fact(ref, display_bbox=display_bbox)
        record["value"]["source"].update(handle=None, bbox=None)
        self.index.records[ref] = record

    def test_declared_box_over_half_the_frame_is_refused(self) -> None:
        self.box_only_panel(FACT_PANEL_EDGE, self.share(0.6))
        self.box_only_panel(FACT_PANEL_OUTSIDE, self.share(0.4))
        found = self.resolve("239FD", fact_refs=[FACT_PANEL_EDGE, FACT_PANEL_OUTSIDE])
        self.assertEqual(reasons(found), [(FACT_PANEL_EDGE, "box_too_large")])
        self.assertEqual([rounded(box) for box in found.boxes], [rounded(self.share(0.4))])

    def test_handle_box_over_half_the_frame_is_refused(self) -> None:
        add_entities(self.outputs, "239FD", [
            {"handle": "5B060", "bbox": self.share(0.6)}, {"handle": "5B040", "bbox": self.share(0.4)},
        ])
        found = self.resolve("239FD", handles=["5B060", "5B040"])
        self.assertEqual(reasons(found), [("5B060", "box_too_large")])
        self.assertEqual([rounded(box) for box in found.boxes], [rounded(self.share(0.4))])

    def test_frameless_sheet_uses_the_entity_extent_for_every_box(self) -> None:
        (self.outputs / "presenter-view" / "sheets" / "239FD" / "index.json").write_text("{}", encoding="utf-8")
        extent = [40939.79433753944, 144739.85892163275, 41634.412175666395, 145031.0]
        self.box_only_panel(FACT_PANEL_EDGE, [41800.0, 144900.0, 41900.0, 144950.0])
        self.box_only_panel(FACT_PANEL, PANEL_BBOX)
        found = self.resolve("239FD", handles=["6B9D"], fact_refs=[FACT_PANEL_EDGE])
        self.assertEqual(rounded(found.frame_bbox), rounded(extent))
        self.assertEqual(reasons(found), [(FACT_PANEL_EDGE, "no_box_on_drawing")])
        self.assertEqual([rounded(box) for box in found.boxes], [rounded(PANEL_H_TEXT)])
        panel = self.resolve("239FD", fact_refs=[FACT_PANEL])
        self.assertEqual([rounded(box) for box in panel.boxes], [rounded([PANEL_BBOX[0], PANEL_BBOX[1], extent[2], PANEL_BBOX[3]])])

    def test_handle_map_reads_only_catalogued_sheets(self) -> None:
        stray = self.outputs / "presenter-view" / "sheets" / "FFFFF"
        stray.mkdir()
        (stray / "index.json").write_text(json.dumps({"frame_bbox": FRAME_239FD}), encoding="utf-8")
        write_jsonl(stray / "entities.jsonl", [{"handle": "5E7B3", "bbox": BEAM_LINES["5E7B3"]}])
        self.assertEqual(handle_drawings(self.outputs)["5E7B3"], ("239FD",))
        found = self.resolve("239FD", fact_refs=[FACT_BEAM_SHEET_FREE])
        self.assertEqual(found.unresolved, ())


if __name__ == "__main__":
    unittest.main()
