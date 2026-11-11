"""WP1-1: plan image transcription (docs/llm-assisted-tools-architecture.md U1, §3.9, WP1-1).

Covers the deterministic image anchors (header and footer marks, pictures too small or
drawn too small, repeats, formats the model does not take); plan.read and plan.search
with the switch off (unchanged but for the pictures' position blocks and counts) and on
(stored transcripts labelled 图片转写·待核对, never said to be checked), and the plan
catalog counting the pictures with one; plan.read_images
through the ToolRuntime on a scripted provider: not wired, switched off, submit and
wait, answered from the store, running and polled, the plan's request budget, a failed
job cooling down, the jobs of a killed process submitted again; the prewarm; who holds a
model or a writer; and a recorded DeepSeek answer replayed
(``tests/fixtures/assist_replay/plan_images``). No test touches the network or holds a key.

Run::
    python -m unittest tests.test_plan_images -v
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

from docx import Document
from docx.oxml import parse_xml
from docx.shared import Cm
from PIL import Image

from cdm_ir.capabilities import plan_image_tools
from cdm_ir.capabilities.assist_background import FAILURE_COOLDOWN_S
from cdm_ir.capabilities.assist_support import AssistServices, ProposalBook
from cdm_ir.capabilities.catalog import APPROVED_GROUND_WRITERS, _catalog_specs
from cdm_ir.capabilities.ground_writer import CapabilityGroundWriter
from cdm_ir.capabilities.models import GroundedAction
from cdm_ir.capabilities.plan_documents_tools import DOCUMENTS_ID, _pictures_said, make_catalog_documents_executor
from cdm_ir.capabilities.plan_image_tools import (
    ORIGIN_PREWARM,
    PLAN_READ_IMAGES_ID,
    SECOND_READ_FAILED,
    PlanImageTranscriber,
    PlanReadImagesExecutor,
    plan_image_executors,
    plan_image_reads,
    plan_read_images_spec,
    prewarm_images_now,
    prewarm_plan_images,
)
from cdm_ir.capabilities.plan_tools import (
    FIGURE_TEXT_LABEL,
    IMAGES_NOT_READ_WARNING,
    IMAGES_PARTLY_READ_WARNING,
    make_plan_intake_executor,
    plan_executors,
)
from cdm_ir.capabilities.registry import CapabilityRegistry
from cdm_ir.capabilities.runtime import GROUND_EMIT_TOKENS, ToolRuntime, ToolRuntimeDenied
from cdm_ir.ground import GroundStore
from cdm_ir.ground.index import GroundIndex, update_ground_index
from cdm_ir.harness import ModelConfig, RequestHeader, SkillRegistry
from cdm_ir.harness.contracts import StopReason, reject_media
from cdm_ir.kernel import RecordScope
from cdm_ir.kernel.store import AppendOnlyJsonlStore
from cdm_ir.llm.assist import AssistRegistry, ReplayProvider, ScriptedProvider
from cdm_ir.llm.assist.jobs import COMPLETED, FAILED, INTERRUPTED
from cdm_ir.plan import assist_tasks
from cdm_ir.plan.assist_tasks import CHECK_VERSION, cross_checked
from cdm_ir.plan.image_transcripts import (
    SECOND_READ_MISSING,
    TRANSCRIBE_TASK_ID,
    TRANSCRIPT_LABEL,
    TRANSCRIPTS_WARNING,
    TranscriptWriter,
)
from cdm_ir.plan.images import (
    ELIGIBLE,
    MODEL_IMAGE_VERSION,
    SKIPPED_DECORATIVE,
    UNSUPPORTED_FORMAT,
    _classify,
    image_id_for,
    model_image,
    read_image_part,
    unique_images,
)
from cdm_ir.plan.inbox import InboxDocument, MemoryPlanInbox
from cdm_ir.plan.parse_docx import IMAGES_UNREADABLE_WARNING, parse_docx_bytes
from cdm_ir.vnext.desktop_bridge.sessions import load_l2_hint
from cdm_ir.vnext.inbox import register_inbox_bytes
from cdm_ir.vnext.ports import CapabilityToolPort, build_capability_registry
from cdm_ir.vnext.providers import ScriptedProvider as TurnScript
from cdm_ir.vnext.runtime import ProjectRuntime, enable_assist_prewarm

try:
    from test_assist_governance import reaches, reaches_model
except ImportError:  # run as tests.test_plan_images
    from tests.test_assist_governance import reaches, reaches_model


PROJECT = "project:plan-images"
SCOPE = RecordScope(project_ref=PROJECT)
ENTRY = "inbox:reference:1a2b3c4d5e6f7a8b"
ON = {"assist": {"enabled": True, "vision": True, "tasks": {TRANSCRIBE_TASK_ID: True}}}
OFF = {"assist": {"enabled": True, "vision": True, "tasks": {TRANSCRIBE_TASK_ID: False}}}
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "assist_replay" / "plan_images"
TABLE_INTRO = "1)混凝土结构各部位砼强度等级详见下表:"
CHART_INTRO = "项目组织机构见下图:"
# What plan text says against what only a picture says: "电梯基坑" is in no paragraph.
NEGATED = "不得说已核对"
CHECKED = re.compile("已核对|校验通过|核对通过")


# --------------------------------------------------------------------------- the plan


def png(width: int, height: int, color: tuple[int, int, int]) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buffer, format="PNG")
    return buffer.getvalue()


def gif(width: int, height: int, color: tuple[int, int, int]) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buffer, format="GIF")
    return buffer.getvalue()


LOGO = png(160, 80, (200, 30, 30))
TABLE = png(480, 320, (240, 240, 240))
TINY = png(40, 12, (30, 160, 30))
CHART = png(360, 300, (30, 30, 200))
DRAWN_SMALL = png(300, 200, (90, 90, 90))
PICTURE_GIF = gif(200, 120, (10, 100, 100))
FOOTER_MARK = png(200, 60, (120, 60, 160))


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def image_id(data: bytes) -> str:
    return image_id_for(sha(data))


def docx_bytes(document: Any) -> bytes:
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def plan_docx(*, header_logo: bool = True, pictures: bool = True) -> bytes:
    """The header's logo again in the body, a table, a picture too small, an org chart, a
    picture drawn under 1 cm, a GIF, and the table placed a second time."""

    document = Document()
    if header_logo:
        document.sections[0].header.paragraphs[0].add_run().add_picture(io.BytesIO(LOGO), width=Cm(3))
    document.add_paragraph("混凝土工程施工方案", style="Title")
    if pictures:
        document.add_picture(io.BytesIO(LOGO), width=Cm(4))
    document.add_paragraph("一、工程概况", style="Heading 1")
    document.add_paragraph("1.3 混凝土概况", style="Heading 2")
    document.add_paragraph(TABLE_INTRO)
    if pictures:
        document.add_picture(io.BytesIO(TABLE), width=Cm(12))
        document.add_picture(io.BytesIO(TINY))
    document.add_paragraph("2)本工程地下室底板、外墙有抗渗要求。")
    document.add_paragraph("三、施工部署", style="Heading 1")
    document.add_paragraph("3.1 组织机构", style="Heading 2")
    document.add_paragraph(CHART_INTRO)
    if pictures:
        document.add_picture(io.BytesIO(CHART), width=Cm(10))
        document.add_picture(io.BytesIO(DRAWN_SMALL), width=Cm(0.5))
        document.add_picture(io.BytesIO(PICTURE_GIF), width=Cm(6))
    document.add_paragraph("3.2 混凝土浇筑", style="Heading 2")
    document.add_paragraph(LATER_TABLE_INTRO)
    if pictures:
        document.add_picture(io.BytesIO(TABLE), width=Cm(12))
    return docx_bytes(document)


LATER_TABLE_INTRO = "各部位强度等级见 1.3 的表格。"
FIGURE_INTRO = "梁的竖直施工缝按下图支模:"
FIGURE_LINES = ("不小于梁高且不小于600mm", "铁丝网片", "梁的竖直施工缝支模方法")
_DRAWING_NS = (
    'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
    'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" '
    'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
    'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
    'xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape" '
    'xmlns:v="urn:schemas-microsoft-com:vml"'
)


def add_text_box(document: Any, lines: tuple[str, ...] = FIGURE_LINES) -> None:
    """A paragraph holding only a Word text-box drawing, and the VML copy Word writes as its fallback."""

    boxes = "".join(f"<w:p><w:r><w:t>{line}</w:t></w:r></w:p>" for line in lines)
    run = (
        f'<w:r {_DRAWING_NS}><mc:AlternateContent><mc:Choice Requires="wps"><w:drawing><wp:inline>'
        '<wp:extent cx="3600000" cy="1800000"/><wp:docPr id="90" name="group"/><a:graphic>'
        '<a:graphicData uri="http://schemas.microsoft.com/office/word/2010/wordprocessingShape">'
        f"<wps:wsp><wps:txbx><w:txbxContent>{boxes}</w:txbxContent></wps:txbx></wps:wsp>"
        "</a:graphicData></a:graphic></wp:inline></w:drawing></mc:Choice>"
        f"<mc:Fallback><w:pict><v:shape><v:textbox><w:txbxContent>{boxes}</w:txbxContent></v:textbox></v:shape></w:pict>"
        "</mc:Fallback></mc:AlternateContent></w:r>"
    )
    document.add_paragraph()._p.append(parse_xml(run))


def add_chart(document: Any) -> None:
    run = (
        f'<w:r {_DRAWING_NS}><w:drawing><wp:inline><wp:extent cx="3600000" cy="1800000"/>'
        '<wp:docPr id="91" name="chart"/><a:graphic>'
        '<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/chart"/>'
        "</a:graphic></wp:inline></w:drawing></w:r>"
    )
    document.add_paragraph()._p.append(parse_xml(run))


def figure_docx(*, chart: bool = False) -> bytes:
    """The table picture under 1.3; under 3.3 a text-box drawing whose text is in no paragraph
    (and a chart)."""

    document = Document()
    document.add_paragraph("一、工程概况", style="Heading 1")
    document.add_paragraph("1.3 混凝土概况", style="Heading 2")
    document.add_paragraph(TABLE_INTRO)
    document.add_picture(io.BytesIO(TABLE), width=Cm(12))
    document.add_paragraph("三、施工部署", style="Heading 1")
    document.add_paragraph("3.3 施工缝", style="Heading 2")
    document.add_paragraph(FIGURE_INTRO)
    add_text_box(document)
    if chart:
        add_chart(document)
    return docx_bytes(document)


def inbox_document(data: bytes, *, entry_id: str = ENTRY) -> InboxDocument:
    return InboxDocument(
        entry_id=entry_id,
        stored_name="file.docx",
        title="混凝土工程施工方案",
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        sha256=sha(data),
        bytes=len(data),
        original_name="混凝土工程施工方案.docx",
        suffix=".docx",
        data=data,
        received_at="2026-11-11T00:00:00+00:00",
    )


TABLE_ANSWER = {
    "task": TRANSCRIBE_TASK_ID,
    "kind": "table",
    "rows": [
        ["结构类别", "", "强度等级", "抗渗等级"],
        ["地下构件", "垫层", "C15", "±0.0以下P8仅用于电梯基坑处"],
        ["", "基础", "C35", ""],
    ],
    "free_text": ["所有拌制混凝土的水泥,必须进行严格的验收."],
    "illegible": False,
    "uncertain": ["r3c4"],
}
TABLE_PAYLOAD = {key: TABLE_ANSWER[key] for key in ("rows", "free_text", "illegible", "uncertain")}
TABLE_PAYLOAD["image_kind"] = "table"
TABLE_WRITTEN = {
    f"r{r}c{c}" for r, row in enumerate(TABLE_ANSWER["rows"], start=1) for c, cell in enumerate(row, start=1) if cell
} | {"t1"}
PHOTO_ANSWER = {"task": TRANSCRIBE_TASK_ID, "kind": "photo", "rows": [], "free_text": [], "illegible": False, "uncertain": []}


def answer_table(_request: Any) -> dict:
    return TABLE_ANSWER


def scripted(script: Any = answer_table) -> ScriptedProvider:
    """Pictures go to the allowed vision model only, so the scripted provider names it."""

    return ScriptedProvider(script, model="deepseek-flash", backend="deepseek")


class Hold:
    """A provider answer that waits until released."""

    def __init__(self, answer: Any = TABLE_ANSWER) -> None:
        self.answer = answer
        self.sent = threading.Event()
        self.release = threading.Event()

    def __call__(self, _request: Any) -> Any:
        self.sent.set()
        self.release.wait(10.0)
        return self.answer


class InFlight:
    """A provider answer that takes a moment and notes the most requests in flight at once."""

    def __init__(self, answer: Any = TABLE_ANSWER, seconds: float = 0.05) -> None:
        self.answer = answer
        self.seconds = seconds
        self.now = 0
        self.most = 0
        self._lock = threading.Lock()

    def __call__(self, _request: Any) -> Any:
        with self._lock:
            self.now += 1
            self.most = max(self.most, self.now)
        time.sleep(self.seconds)
        with self._lock:
            self.now -= 1
        return self.answer


def until(predicate, timeout: float = 5.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [text for item in value.values() for text in strings(item)]
    if isinstance(value, (list, tuple)):
        return [text for item in value for text in strings(item)]
    return []


# --------------------------------------------------------------------------- harness


class Project:
    """One plan in a memory inbox, ingested into a temp Ground; assist services on a
    scripted provider under ``root``; plan.read, plan.search and plan.read_images."""

    def __init__(
        self,
        case: unittest.TestCase,
        *,
        root: Path | None = None,
        data: bytes | None = None,
        settings: dict | None = ON,
        provider: Any = None,
        wait_cap_s: float | None = None,
        wall_clock: Any = None,
        cache: bool = False,
    ) -> None:
        if root is None:
            tmp = tempfile.TemporaryDirectory(prefix="plan-images-")
            case.addCleanup(tmp.cleanup)
            root = Path(tmp.name)
        self.case = case
        self.root = root
        self.document = inbox_document(data or plan_docx())
        self.inbox = MemoryPlanInbox([self.document])
        self.settings_path = root / "settings" / "project.json"
        self.set_settings(settings)
        self.provider = provider if provider is not None else scripted()
        registry = AssistRegistry()
        assist_tasks.register(registry)
        self.services = AssistServices(
            project_ref=PROJECT,
            proposals_path=root / "workspace" / "assist.jsonl",
            audit_path=root / "assist" / "calls.jsonl",
            jobs_path=root / "assist" / "jobs.jsonl",
            cache_dir=root / "cache" / "llm" if cache else None,
            project_settings_path=self.settings_path,
            environ={"CDM_IR_ASSIST": "1"},
            provider=self.provider,
            registry=registry,
            wall_clock=wall_clock or time.time,
            wait_cap_s=wait_cap_s,
        )
        case.addCleanup(self.services.close)
        ground = root / "ground" / "facts.jsonl"
        ground.parent.mkdir(parents=True, exist_ok=True)
        spec = next(spec for spec, _d, _e in _catalog_specs() if spec.capability_id == "plan.intake")
        context = SimpleNamespace(
            writer=CapabilityGroundWriter(GroundStore(ground), spec), scope=SCOPE,
            session_ref="session:test", action=SimpleNamespace(action_id="action:test"),
        )
        intake = make_plan_intake_executor(self.inbox)({"inbox_entry_id": ENTRY}, context)
        case.assertEqual(intake["status"], "ok", intake)
        update_ground_index(ground, root / "ground" / "index.sqlite")
        self.index = GroundIndex(root / "ground" / "index.sqlite")
        self.catalog = CapabilityRegistry()
        spec = plan_read_images_spec()
        self.catalog.register(spec, plan_image_executors(self.services, plan_inbox=self.inbox)[spec.capability_id])

    def set_settings(self, settings: dict | None) -> None:
        if settings is None:
            self.settings_path.unlink(missing_ok=True)
            return
        self.settings_path.parent.mkdir(parents=True, exist_ok=True)
        self.settings_path.write_text(json.dumps(settings), encoding="utf-8")

    def plan_tool(self, capability_id: str, parameters: dict, *, wired: bool = True) -> dict:
        executors = plan_executors(
            plan_inbox=self.inbox, image_reads=plan_image_reads(self.services) if wired else None,
        )
        context = SimpleNamespace(scope=SCOPE, index=self.index, session_ref="desktop:s1", action=None)
        return executors[capability_id](parameters, context)

    def read(self, *, wired: bool = True, **parameters: Any) -> dict:
        return self.plan_tool("plan.read", {"inbox_entry_id": ENTRY, **parameters}, wired=wired)

    def search(self, text: str, *, wired: bool = True) -> dict:
        return self.plan_tool("plan.search", {"inbox_entry_id": ENTRY, "text": text}, wired=wired)

    def documents(self) -> dict:
        """ui.catalog.documents as the project's tool registry wires it."""

        registry = build_capability_registry(self.index, plan_inbox=self.inbox, assist=self.services)
        version = next(spec.version for spec in registry.specs() if spec.capability_id == DOCUMENTS_ID)
        context = SimpleNamespace(scope=SCOPE, index=self.index, session_ref="desktop:s1", action=None)
        return registry.resolve(DOCUMENTS_ID, version)[1]({}, context)

    def read_images(self, *ids: str, session: str = "desktop:s1", entry_id: str = ENTRY) -> dict:
        spec = plan_read_images_spec()
        digest = hashlib.sha256(spec.capability_id.encode("utf-8")).hexdigest()
        action = GroundedAction(
            action_id=f"test:{spec.capability_id}",
            goal="plan images test",
            capability_id=spec.capability_id,
            capability_version=spec.version,
            parameters={"inbox_entry_id": entry_id, "image_ids": list(ids)},
            scope=SCOPE,
            allowed_fact_refs=("desktop:empty-context",),
            allowed_object_types=(),
            allowed_properties=(),
            required_validators=spec.validators,
            skill_ref="constitution.grounded",
            skill_content_hash=digest,
            context_snapshot_hash=digest,
            schema_content_hashes=(digest,),
            model_version_hash=digest,
            session_ref=session,
        )
        return ToolRuntime(self.catalog).execute(action).output

    def store(self, data: bytes = TABLE, payload: dict | None = None, **meta: Any) -> Any:
        writer = TranscriptWriter(self.root / "workspace" / "assist.jsonl", project_ref=PROJECT)
        return writer.save(
            sha(data), payload or TABLE_PAYLOAD, prompt_version=assist_tasks.PROMPT_VERSION,
            model="scripted-model", thinking="max", call_ref="assist-call:test", **meta,
        )

    def transcriber(self) -> PlanImageTranscriber:
        return PlanImageTranscriber(self.services, self.inbox)

    def stream(self) -> list[dict]:
        path = self.root / "workspace" / "assist.jsonl"
        if not path.is_file():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]

    def wait_jobs(self, timeout: float = 5.0) -> None:
        jobs = self.services.jobs
        self.case.assertTrue(until(lambda: not any(
            view is not None and view.active
            for view in (jobs.latest(self.transcriber().key(self.transcriber().entry(), sha(data)))
                         for data in (TABLE, CHART, PICTURE_GIF))
        ), timeout))


def never_checked(case: unittest.TestCase, output: dict) -> None:
    """No text of ``output`` says a transcript was checked (the hint "不得说已核对" aside)."""

    for text in strings(output):
        case.assertIsNone(CHECKED.search(text.replace(NEGATED, "")), text)


def images_of(output: dict) -> dict[str, dict]:
    """Image blocks by id, each at its first place."""

    blocks: dict[str, dict] = {}
    for block in output["data"].get("images") or ():
        blocks.setdefault(block["image_id"], block)
    return blocks


# --------------------------------------------------------------------------- anchors


class AnchorTests(unittest.TestCase):
    def test_pictures_are_placed_and_filtered_by_content_and_size(self) -> None:
        anchors = parse_docx_bytes(plan_docx(), entry_id=ENTRY).image_anchors
        rows = [(anchor.image_id, anchor.status, anchor.reason, anchor.section_path, anchor.repeat) for anchor in anchors]
        self.assertEqual(rows, [
            (image_id(LOGO), SKIPPED_DECORATIVE, "header_footer_image", "", False),
            (image_id(TABLE), ELIGIBLE, None, "1.3", False),
            (image_id(TINY), SKIPPED_DECORATIVE, "too_small", "1.3", False),
            (image_id(CHART), ELIGIBLE, None, "3.1", False),
            (image_id(DRAWN_SMALL), SKIPPED_DECORATIVE, "too_small", "3.1", False),
            (image_id(PICTURE_GIF), ELIGIBLE, None, "3.1", False),
            (image_id(TABLE), ELIGIBLE, None, "3.2", True),
        ])
        self.assertEqual([anchor.ordinal for anchor in anchors], list(range(1, 8)))
        self.assertEqual(len(unique_images(anchors)), 6)
        table = anchors[1]
        self.assertEqual((table.sha256, table.media_type, table.width, table.height), (sha(TABLE), "image/png", 480, 320))
        self.assertTrue(table.after_paragraph_id)
        self.assertEqual(read_image_part(plan_docx(), table.part_name), TABLE)

    def test_findings_name_a_picture_by_where_it_sits(self) -> None:
        from cdm_ir.capabilities.review_findings_tools import image_places

        self.assertEqual(image_places(parse_docx_bytes(plan_docx(), entry_id=ENTRY)), {
            image_id(LOGO): "方案第 1 张图片",
            image_id(TABLE): "1.3 节第 1 张图片",
            image_id(TINY): "1.3 节第 2 张图片",
            image_id(CHART): "3.1 节第 1 张图片",
            image_id(DRAWN_SMALL): "3.1 节第 2 张图片",
            image_id(PICTURE_GIF): "3.1 节第 3 张图片",
        })

    def test_without_a_header_mark_the_logo_is_a_picture_like_any_other(self) -> None:
        anchors = parse_docx_bytes(plan_docx(header_logo=False), entry_id=ENTRY).image_anchors
        self.assertEqual((anchors[0].status, anchors[0].reason), (ELIGIBLE, None))

    def test_a_plan_without_pictures_has_no_anchors(self) -> None:
        parsed = parse_docx_bytes(plan_docx(pictures=False, header_logo=True), entry_id=ENTRY)
        self.assertEqual(parsed.image_anchors, [])

    def test_formats_the_model_does_not_take(self) -> None:
        self.assertEqual(_classify("image/x-wmf", None, None, None, False), (UNSUPPORTED_FORMAT, "wmf"))
        self.assertEqual(_classify("image/x-emf", None, None, None, False), (UNSUPPORTED_FORMAT, "emf"))
        self.assertEqual(_classify("image/svg+xml", 100, 100, None, False), (UNSUPPORTED_FORMAT, "svg"))
        self.assertEqual(_classify("application/octet-stream", 100, 100, None, False), (UNSUPPORTED_FORMAT, "unknown_format"))
        self.assertEqual(_classify("image/png", None, None, None, False), (UNSUPPORTED_FORMAT, "unreadable_image"))

    def test_pictures_go_to_the_model_enlarged_up_to_the_provider_edge(self) -> None:
        anchors = parse_docx_bytes(plan_docx(), entry_id=ENTRY).image_anchors

        def sent(anchor: Any, data: bytes) -> tuple[str, tuple[int, int], str]:
            payload, media_type = model_image(anchor, data)
            with Image.open(io.BytesIO(payload)) as image:
                return media_type, image.size, image.format

        self.assertEqual(sent(anchors[1], TABLE), ("image/png", (960, 640), "PNG"))
        self.assertEqual(sent(anchors[5], PICTURE_GIF), ("image/png", (400, 240), "PNG"))
        wide = png(1200, 300, (240, 240, 240))
        self.assertEqual(sent(replace(anchors[1], media_type="image/png"), wide), ("image/png", (1600, 400), "PNG"))
        large = png(1800, 900, (240, 240, 240))
        self.assertEqual(model_image(anchors[1], large), (large, "image/png"))
        buffer = io.BytesIO()
        Image.new("RGB", (500, 400), (20, 20, 20)).save(buffer, format="JPEG")
        photo = replace(anchors[1], media_type="image/jpeg")
        self.assertEqual(sent(photo, buffer.getvalue()), ("image/png", (1000, 800), "PNG"))
        with mock.patch("cdm_ir.plan.images.MAX_ENLARGED_BYTES", 1):
            self.assertEqual(model_image(photo, buffer.getvalue()), (buffer.getvalue(), "image/jpeg"))
            self.assertEqual(sent(anchors[5], PICTURE_GIF), ("image/png", (200, 120), "PNG"))
        with self.assertRaises(ValueError):
            model_image(replace(anchors[1], media_type="image/x-wmf"), TABLE)


# --------------------------------------------------------------------------- switched off


class SwitchedOffTests(unittest.TestCase):
    def test_plan_read_off_adds_only_the_positions_and_ignores_stored_transcripts(self) -> None:
        project = Project(self, settings=OFF)
        project.store()
        unwired = project.read(wired=False)
        off = project.read()
        for output in (unwired, off):
            self.assertNotIn("assist", output["data"])
            for block in output["data"]["images"]:
                self.assertIsNone(block["transcript"])
                self.assertIn(block["transcript_status"], ("disabled", SKIPPED_DECORATIVE))
            self.assertIn(IMAGES_NOT_READ_WARNING, output["warnings"])
            self.assertNotIn(TRANSCRIPTS_WARNING, output["warnings"])
            self.assertNotIn("图片转写", output["summary"])
            self.assertFalse([hint for hint in output.get("next_hints") or () if hint.get("tool") == PLAN_READ_IMAGES_ID])
            coverage = output["data"]["reading_coverage"]
            self.assertEqual(coverage["embedded_images"], "not_transcribed")
            self.assertEqual(coverage["image_counts"], {
                "body": 6, "eligible": 3, "skipped_decorative": 3, "unsupported_format": 0,
            })
        # The switch's reason is the only difference, wired or not.
        for output in (unwired, off):
            for block in output["data"]["images"]:
                block.pop("reason", None)
        self.assertEqual(unwired, off)
        chunk = next(chunk for chunk in off["data"]["chunks"] if chunk["text"] == TABLE_INTRO)
        table = images_of(off)[image_id(TABLE)]
        self.assertEqual(table["paragraph_id"], chunk["paragraph_id"])
        self.assertEqual((table["section_path"], table["width"], table["height"]), ("1.3", 480, 320))

    def test_plan_search_off_reads_no_transcript(self) -> None:
        project = Project(self, settings=OFF)
        project.store()
        output = project.search("电梯基坑")
        self.assertEqual(output["status"], "empty")
        self.assertNotIn("image_transcript", output["data"]["match_counts"])
        self.assertNotIn("image_transcripts", output["data"]["reading_coverage"])
        self.assertEqual(project.search("电梯基坑", wired=False)["summary"], output["summary"])

    def test_the_plan_catalog_off_counts_no_transcript(self) -> None:
        project = Project(self, settings=OFF)
        project.store()
        output = project.documents()
        [plan] = output["data"]["plans"]
        self.assertEqual((plan["image_count"], plan["transcribed_image_count"]), (6, 0))
        self.assertTrue(output["summary"].endswith("。方案图片未转写（共 6 张），图片内容未核对。"), output["summary"])
        # Not wired, as on the HTTP documents route: the count is not known, so it is left out.
        context = SimpleNamespace(scope=SCOPE, index=project.index, session_ref="desktop:s1", action=None)
        bare = make_catalog_documents_executor(plan_inbox=project.inbox, bound_index=project.index)({}, context)
        self.assertNotIn("transcribed_image_count", bare["data"]["plans"][0])
        self.assertEqual(bare["summary"], output["summary"])

    def test_plan_read_images_switched_off_asks_no_model(self) -> None:
        for settings, reason in ((OFF, "task_disabled"), ({"assist": {"enabled": True, "tasks": {TRANSCRIBE_TASK_ID: True}}}, "vision_disabled"), (None, "project_disabled")):
            with self.subTest(reason):
                project = Project(self, settings=settings)
                output = project.read_images(image_id(TABLE))
                self.assertEqual(output["status"], "empty")
                self.assertEqual((output["data"]["assist"]["status"], output["data"]["assist"]["reason"]), ("disabled", reason))
                self.assertEqual(images_of(output)[image_id(TABLE)]["transcript_status"], "disabled")
                self.assertEqual(project.provider.calls, [])
                self.assertFalse((project.root / "assist" / "jobs.jsonl").exists())
                self.assertIn("不要重试", output["data"]["recovery_hint"])

    def test_not_wired(self) -> None:
        document = inbox_document(plan_docx())
        output = PlanReadImagesExecutor(None, MemoryPlanInbox([document]))(
            {"inbox_entry_id": ENTRY, "image_ids": [image_id(TABLE)]},
        )
        self.assertEqual(output["status"], "empty")
        self.assertEqual(output["data"]["assist"], {"status": "unavailable", "reason": "assist_not_wired"})
        self.assertEqual(output["next_hints"], [])


# --------------------------------------------------------------------------- stored transcripts


class TranscriptReadTests(unittest.TestCase):
    def setUp(self) -> None:
        self.project = Project(self)
        self.stored = self.project.store()

    def test_plan_read_shows_the_transcript_labelled_and_points_at_the_rest(self) -> None:
        output = self.project.read()
        table = images_of(output)[image_id(TABLE)]
        transcript = table["transcript"]
        self.assertEqual(transcript["label"], TRANSCRIPT_LABEL)
        self.assertEqual((transcript["origin"], transcript["status"]), ("llm_transcription", "proposed"))
        self.assertEqual(transcript["rows"], TABLE_ANSWER["rows"])
        self.assertEqual(transcript["uncertain"], ["r3c4"])
        self.assertEqual(transcript["proposal_ref"], self.stored.record_id)
        self.assertEqual(images_of(output)[image_id(CHART)]["transcript_status"], "not_run")
        self.assertIn(TRANSCRIPTS_WARNING, output["warnings"])
        self.assertIn(IMAGES_PARTLY_READ_WARNING, output["warnings"])
        self.assertIn(TRANSCRIPT_LABEL, output["summary"])
        self.assertEqual(output["data"]["assist"]["status"], "applied")
        self.assertEqual(output["data"]["assist"]["proposal_refs"], [self.stored.record_id])
        coverage = output["data"]["reading_coverage"]
        self.assertEqual(coverage["embedded_images"], "partially_transcribed")
        self.assertEqual(coverage["image_counts"]["transcribed"], 1)
        [hint] = [hint for hint in output["next_hints"] if hint["tool"] == PLAN_READ_IMAGES_ID]
        self.assertEqual(hint["args"], {"inbox_entry_id": ENTRY, "image_ids": [image_id(CHART), image_id(PICTURE_GIF)]})
        never_checked(self, output)

    def test_plan_search_finds_a_transcript_row_and_says_what_it_is(self) -> None:
        output = self.project.search("电梯基坑")
        self.assertEqual(output["status"], "ok")
        [hit] = output["data"]["hits"]
        self.assertEqual((hit["match"], hit["source"], hit["label"]), ("image_transcript", "image_transcript", TRANSCRIPT_LABEL))
        self.assertEqual((hit["image_id"], hit["place"], hit["section_path"]), (image_id(TABLE), "r2", "1.3"))
        self.assertIn("电梯基坑", hit["quote"])
        self.assertEqual(hit["header"], "结构类别 |  | 强度等级 | 抗渗等级")
        self.assertEqual(hit["proposal_ref"], self.stored.record_id)
        self.assertNotIn("uncertain", hit)
        self.assertEqual(output["data"]["match_counts"]["image_transcript"], 1)
        self.assertEqual(
            output["summary"],
            "施工方案侧：「电梯基坑」方案文字未命中，命中图片转写 1 条（待核对，非方案原文）。"
            "引用须注明“图片转写·待核对”与图片位置，不得当图纸事实，不得说已核对。",
        )
        [hint] = [hint for hint in output["next_hints"] if hint["tool"] == PLAN_READ_IMAGES_ID]
        self.assertIn("引用时写图片位置（章节、第几张图），不写 img: 编号", hint["why"])
        self.assertEqual(hint["args"]["image_ids"], [image_id(TABLE)])
        never_checked(self, output)
        # A hit on a cell in doubt says so, to the agent too.
        doubted = self.project.search("C35")
        self.assertTrue(doubted["data"]["hits"][-1].get("uncertain"))
        self.assertIn("其中 1 条看不清", doubted["summary"])
        self.assertFalse(doubted["summary"].endswith("…"), doubted["summary"])

    def test_a_word_in_no_text_and_no_transcript_names_the_pictures_not_read(self) -> None:
        output = self.project.search("C40")
        self.assertEqual(output["status"], "empty")
        self.assertIn("图片的模型转写", output["summary"])
        self.assertIn("2 张图片没有转写", output["summary"])
        [hint] = [hint for hint in output["next_hints"] if hint["tool"] == PLAN_READ_IMAGES_ID]
        self.assertEqual(hint["args"]["image_ids"], [image_id(CHART), image_id(PICTURE_GIF)])
        never_checked(self, output)

    def test_with_no_model_to_call_nothing_points_at_plan_read_images(self) -> None:
        registry = AssistRegistry()
        assist_tasks.register(registry)
        services = AssistServices(
            project_ref=PROJECT,
            proposals_path=self.project.root / "workspace" / "assist.jsonl",
            project_settings_path=self.project.settings_path,
            environ={"CDM_IR_ASSIST": "1", "CDM_IR_REAL_LLM_DISABLED": "1"},
            registry=registry,
        )
        self.addCleanup(services.close)
        reads = plan_image_reads(services)
        self.assertEqual((reads.switch(), reads.transcription_blocked()), (None, "real_llm_disabled"))
        executors = plan_executors(plan_inbox=self.project.inbox, image_reads=reads)
        context = SimpleNamespace(scope=SCOPE, index=self.project.index, session_ref="desktop:s1", action=None)
        read = executors["plan.read"]({"inbox_entry_id": ENTRY}, context)
        shown = images_of(read)
        self.assertEqual(shown[image_id(TABLE)]["transcript"]["rows"], TABLE_ANSWER["rows"])
        self.assertEqual(
            (shown[image_id(CHART)]["transcript_status"], shown[image_id(CHART)]["reason"]),
            ("unavailable", "real_llm_disabled"),
        )
        self.assertIn("2 张图片尚未转写，现在调不了模型", read["summary"])
        searched = executors["plan.search"]({"inbox_entry_id": ENTRY, "text": "C40"}, context)
        self.assertEqual(searched["status"], "empty")
        for output in (read, searched):
            self.assertNotIn(PLAN_READ_IMAGES_ID, output["summary"])
            self.assertFalse([hint for hint in output.get("next_hints") or () if hint.get("tool") == PLAN_READ_IMAGES_ID])

    def test_every_picture_transcribed_reads_as_such(self) -> None:
        for data in (CHART, PICTURE_GIF):
            self.project.store(data, {"image_kind": "drawing", "rows": [], "free_text": ["项目经理"], "illegible": False, "uncertain": []})
        output = self.project.read()
        self.assertEqual(output["data"]["reading_coverage"]["embedded_images"], "transcribed_by_model")
        self.assertEqual(output["warnings"], [TRANSCRIPTS_WARNING])
        self.assertFalse([hint for hint in output.get("next_hints") or () if hint.get("tool") == PLAN_READ_IMAGES_ID])

    def test_the_plan_catalog_counts_the_pictures_plan_read_shows_a_transcript_of(self) -> None:
        output = self.project.documents()
        [plan] = output["data"]["plans"]
        self.assertEqual(
            (plan["image_count"], plan["header_footer_image_count"], plan["transcribed_image_count"], plan["images_transcribed"]),
            (6, 0, 1, False),
        )
        self.assertEqual(
            output["summary"],
            "已上传方案 1 份（入库 1 份）：混凝土工程施工方案.docx；图纸集 0 张。"
            "方案图片 6 张，1 张有转写（图片转写·待核对），5 张未转写、内容未核对。",
        )
        never_checked(self, output)
        said = {
            (2, 2, 0): "方案图片 2 张都有转写（图片转写·待核对）。",
            (7, 6, 1): "方案图片 7 张（页眉页脚 1 张不转写），其余 6 张都有转写（图片转写·待核对）。",
            (7, 5, 1): "方案图片 7 张（页眉页脚 1 张不转写），5 张有转写（图片转写·待核对），1 张未转写、内容未核对。",
            (7, 0, 1): "方案图片未转写（共 7 张），图片内容未核对。",
        }
        for (pictures, transcribed, page), expected in said.items():
            row = {"image_count": pictures, "transcribed_image_count": transcribed, "header_footer_image_count": page}
            self.assertEqual(_pictures_said([row]), expected)
        self.assertEqual(_pictures_said([{"image_count": 0}, {"image_count": 0, "transcribed_image_count": 0}]), "")
        spec = next(spec for spec, _d, _e in _catalog_specs() if spec.capability_id == DOCUMENTS_ID)
        self.assertIn(f"方案图片有转写的按转写、标“{TRANSCRIPT_LABEL}”，未转写的内容未核对", spec.purpose)
        self.assertNotIn("图片未转写", spec.purpose)
        hint = load_l2_hint(DOCUMENTS_ID)
        self.assertIn(f"transcribed_image_count 是 plan.read 会附上转写的图片张数，转写是“{TRANSCRIPT_LABEL}”", hint)
        self.assertIn("其余图片未转写，内容未核对，不得声称读过", hint)

    def test_the_plan_catalog_tells_pictures_only_in_page_headers_and_footers_apart(self) -> None:
        document = Document()
        document.sections[0].footer.paragraphs[0].add_run().add_picture(io.BytesIO(FOOTER_MARK), width=Cm(2))
        document.add_paragraph("混凝土工程施工方案", style="Title")
        document.add_paragraph(TABLE_INTRO)
        document.add_picture(io.BytesIO(TABLE), width=Cm(12))
        data = docx_bytes(document)
        self.assertEqual([anchor.sha256 for anchor in parse_docx_bytes(data, entry_id=ENTRY).image_anchors], [sha(TABLE)])
        project = Project(self, data=data)
        output = project.documents()
        [plan] = output["data"]["plans"]
        self.assertEqual((plan["image_count"], plan["header_footer_image_count"], plan["transcribed_image_count"]), (2, 1, 0))
        self.assertTrue(output["summary"].endswith("。方案图片未转写（共 2 张），图片内容未核对。"), output["summary"])
        project.store()
        summary = project.documents()["summary"]
        self.assertTrue(
            summary.endswith("。方案图片 2 张（页眉页脚 1 张不转写），其余 1 张都有转写（图片转写·待核对）。"), summary,
        )

    def test_a_paragraph_is_flagged_only_while_a_picture_after_it_has_no_transcript(self) -> None:
        def flagged(output: dict) -> set[str]:
            return {chunk["text"] for chunk in output["data"]["chunks"] if chunk.get("images_after")}

        # The table again after LATER_TABLE_INTRO is transcribed; the tiny picture after TABLE_INTRO is not.
        read = flagged(self.project.read())
        self.assertNotIn(LATER_TABLE_INTRO, read)
        self.assertTrue({TABLE_INTRO, CHART_INTRO} <= read, read)
        self.assertIn(LATER_TABLE_INTRO, flagged(Project(self, settings=OFF).read()))
        hit = next(card for card in self.project.search("各部位强度等级")["data"]["hits"] if card["match"] == "body")
        self.assertNotIn("images_after", hit)


# --------------------------------------------------------------------------- drawn figures


class FigureTests(unittest.TestCase):
    """Word shapes and text boxes hold plan text no picture transcript has (§3.3 of the real plan)."""

    def test_text_boxes_are_read_once_and_a_chart_is_counted(self) -> None:
        parsed = parse_docx_bytes(figure_docx(chart=True), entry_id=ENTRY)
        shapes, chart = parsed.figures
        self.assertEqual((shapes.kind, shapes.texts, shapes.section_path), ("shapes", FIGURE_LINES, "3.3"))
        intro = next(item for item in parsed.paragraphs if item.text == FIGURE_INTRO)
        self.assertEqual(shapes.after_paragraph_id, intro.paragraph_id)
        self.assertEqual((chart.kind, chart.texts), ("chart", ()))
        self.assertNotIn("600mm", parsed.normalized_text)
        self.assertEqual(len(parsed.image_anchors), 1)

    def test_every_picture_transcribed_is_not_the_whole_plan_while_a_text_box_is_left(self) -> None:
        project = Project(self, data=figure_docx())
        project.store()
        read = project.read()
        coverage = read["data"]["reading_coverage"]
        self.assertEqual((coverage["embedded_images"], coverage["image_counts"]["transcribed"]), ("partially_transcribed", 1))
        self.assertEqual(coverage["figure_counts"], {"body": 1, "text_read": 1})
        self.assertIn(IMAGES_PARTLY_READ_WARNING, read["warnings"])
        [figure] = read["data"]["figures"]
        self.assertEqual(
            (figure["figure_kind"], figure["texts"], figure["label"], figure["drawing"], figure["section_path"]),
            ("shapes", list(FIGURE_LINES), FIGURE_TEXT_LABEL, "not_read", "3.3"),
        )
        self.assertIn("本页 1 处 Word 图形的文字已列出，图形未读。", read["summary"])
        absent = project.search("钢筋笼")
        self.assertEqual(absent["status"], "empty")
        self.assertEqual(absent["data"]["reading_coverage"]["embedded_images"], "partially_transcribed")
        self.assertEqual(
            absent["summary"],
            "施工方案侧：查过参数、正文、图形内文本框文字和 1 张图片的模型转写（图片转写·待核对），"
            "都没有「钢筋笼」；1 处 Word 图形只读了其中的文字，图形未读；转写可能有遗漏。",
        )
        found = project.search("不小于600mm")
        [hit] = found["data"]["hits"]
        self.assertEqual(
            (hit["match"], hit["label"], hit["quote"], hit["section_path"], hit["figure_id"]),
            ("figure_text", FIGURE_TEXT_LABEL, FIGURE_LINES[0], "3.3", figure["figure_id"]),
        )
        self.assertEqual(found["data"]["match_counts"]["figure_text"], 1)
        self.assertIn("命中图形内文本框文字 1 条（方案原文，图形未读）", found["summary"])
        self.assertFalse(found["summary"].endswith("…"), found["summary"])

    def test_a_chart_s_text_is_said_not_read(self) -> None:
        output = Project(self, data=figure_docx(chart=True), settings=OFF).search("钢筋笼")
        self.assertEqual(output["data"]["reading_coverage"]["figure_counts"], {"body": 2, "text_read": 1})
        self.assertEqual(
            output["summary"],
            "施工方案侧：查过参数、正文和图形内文本框文字，方案文字中没有「钢筋笼」；另有 1 张嵌入图片未转写，"
            "图片内容未核对；1 处 Word 图形只读了其中的文字，图形未读；1 处图表或 SmartArt 的文字未读。",
        )


class WarningTests(unittest.TestCase):
    """The agent repeats warnings as they stand: sentences, never codes."""

    SNAKE_CODE = re.compile(r"(?<![A-Za-z0-9_])[a-z][a-z0-9]*(?:_[a-z0-9]+)+(?![A-Za-z0-9_])")

    def test_warnings_are_sentences(self) -> None:
        on = Project(self)
        on.store()
        off = Project(self, settings=OFF)
        outputs = [
            on.read(), on.search("电梯基坑"), on.search("C40"), on.read_images(image_id(CHART)),
            off.read(), off.search("C40"), Project(self, data=figure_docx()).read(),
        ]
        warnings = [warning for output in outputs for warning in output.get("warnings") or ()]
        self.assertTrue({TRANSCRIPTS_WARNING, IMAGES_NOT_READ_WARNING, IMAGES_PARTLY_READ_WARNING} <= set(warnings))
        for warning in warnings:
            self.assertIsNone(self.SNAKE_CODE.search(warning), warning)
        with mock.patch("cdm_ir.plan.parse_docx.image_anchors", side_effect=KeyError("word/media/image1.png")):
            parsed = parse_docx_bytes(plan_docx(), entry_id=ENTRY)
        self.assertEqual(parsed.warnings, [IMAGES_UNREADABLE_WARNING])


# --------------------------------------------------------------------------- plan.read_images


class ReadImagesTests(unittest.TestCase):
    def test_submits_waits_and_answers_from_the_store_after(self) -> None:
        project = Project(self)
        output = project.read_images(image_id(TABLE))
        self.assertEqual(output["status"], "ok", output)
        transcript = images_of(output)[image_id(TABLE)]["transcript"]
        self.assertEqual((transcript["label"], transcript["rows"]), (TRANSCRIPT_LABEL, TABLE_ANSWER["rows"]))
        assist = output["data"]["assist"]
        self.assertEqual((assist["status"], assist["model_calls"], assist["transcribed"]), ("completed", 2, 1))
        self.assertEqual(output["refs"]["drafts"], assist["proposal_refs"])
        self.assertEqual(output["warnings"], [TRANSCRIPTS_WARNING])
        self.assertEqual(transcript["read_check"], {"reads": 2, "places": 10, "agreed": 10, "all_uncertain": False})
        self.assertEqual(transcript["uncertain"], TABLE_ANSWER["uncertain"])
        never_checked(self, output)
        first, second = project.provider.calls
        for request in (first, second):
            self.assertEqual(request.task_id, TRANSCRIBE_TASK_ID)
            [image] = request.images
            self.assertEqual(image.ref, "plan-image:" + sha(TABLE))
            with Image.open(io.BytesIO(image.data)) as sent:
                self.assertEqual(sent.size, (960, 640))
            for plan_text in (TABLE_INTRO, "混凝土概况", "工程概况", ENTRY):
                self.assertNotIn(plan_text, request.prompt)
        self.assertNotEqual(first.prompt, second.prompt)
        [record] = project.stream()
        self.assertEqual((record["record_type"], record["basis"], record["origin"]), ("Claim", "llm_transcription", "llm"))
        meta = record["value"]["transcription"]
        self.assertEqual((meta["label"], meta["image_version"]), (TRANSCRIPT_LABEL, MODEL_IMAGE_VERSION))
        self.assertEqual(meta["read_check"]["reads"], 2)
        self.assertTrue(meta["read_check"]["call_ref"])
        self.assertEqual(record["value"]["transcript"]["rows"], TABLE_ANSWER["rows"])
        again = project.read_images(image_id(TABLE))
        self.assertEqual(again["data"]["assist"]["model_calls"], 0)
        self.assertEqual(len(project.provider.calls), 2)
        self.assertEqual(images_of(again)[image_id(TABLE)]["transcript"], transcript)

    def test_a_gif_goes_to_the_model_as_png(self) -> None:
        project = Project(self)
        output = project.read_images(image_id(PICTURE_GIF))
        self.assertEqual(output["status"], "ok", output)
        self.assertEqual(len(project.provider.calls), 2)
        for request in project.provider.calls:
            self.assertEqual(request.images[0].media_type, "image/png")
            with Image.open(io.BytesIO(request.images[0].data)) as sent:
                self.assertEqual((sent.format, sent.size), ("PNG", (400, 240)))

    def test_pictures_not_read_and_ids_not_known(self) -> None:
        project = Project(self)
        output = project.read_images(image_id(LOGO), image_id(TINY))
        self.assertEqual(output["status"], "empty")
        self.assertEqual((output["data"]["assist"]["status"], output["data"]["assist"]["reason"]), ("completed", "nothing_to_read"))
        self.assertEqual({block["transcript_status"] for block in output["data"]["images"]}, {SKIPPED_DECORATIVE})
        unknown = project.read_images("img:0000000000000000")
        self.assertEqual((unknown["status"], unknown["error"]["code"]), ("error", "not_found"))
        other = project.read_images(image_id(TABLE), entry_id="inbox:reference:ffffffffffffffff")
        self.assertEqual(other["error"]["code"], "not_found")
        executor = plan_image_executors(project.services, plan_inbox=project.inbox)[PLAN_READ_IMAGES_ID]
        for ids in (["IMG-1"], [f"img:{index:016x}" for index in range(9)], []):
            with self.subTest(ids=ids):
                with self.assertRaises(ToolRuntimeDenied):
                    project.read_images(*ids)
                refused = executor({"inbox_entry_id": ENTRY, "image_ids": ids})
                self.assertEqual((refused["status"], refused["error"]["code"]), ("error", "invalid_args"))
        self.assertEqual(project.provider.calls, [])

    def test_running_jobs_come_back_with_a_poll_and_then_the_transcript(self) -> None:
        hold = Hold()
        project = Project(self, provider=scripted(hold), wait_cap_s=0.05)
        self.addCleanup(hold.release.set)
        output = project.read_images(image_id(TABLE), image_id(CHART))
        self.assertEqual(output["status"], "empty")
        assist = output["data"]["assist"]
        self.assertEqual(assist["status"], "running")
        self.assertGreaterEqual(assist["poll_after_s"], 15)
        self.assertEqual(assist["job"]["jobs"], 2)
        self.assertEqual({block["transcript_status"] for block in output["data"]["images"]}, {"running"})
        [hint] = output["next_hints"]
        self.assertEqual(hint["args"], {"inbox_entry_id": ENTRY, "image_ids": [image_id(TABLE), image_id(CHART)]})
        self.assertIn("同样的参数", output["data"]["recovery_hint"])
        self.assertTrue(hold.sent.wait(5.0))
        hold.release.set()
        project.wait_jobs()
        polled = project.read_images(image_id(TABLE), image_id(CHART))
        self.assertEqual(polled["status"], "ok")
        self.assertEqual(polled["data"]["assist"]["status"], "completed")
        self.assertEqual(len(project.provider.calls), 4)
        self.assertEqual(polled["next_hints"], [])

    def test_the_plan_budget_counts_every_request_and_starts_no_job_without_both_reads(self) -> None:
        project = Project(self)
        with mock.patch.object(plan_image_tools, "PLAN_IMAGE_MAX_CALLS", 3):
            read = project.read_images(image_id(TABLE))
            self.assertEqual(read["status"], "ok")
            output = project.read_images(image_id(CHART))
            self.assertEqual(prewarm_images_now(project.transcriber()), [])
        self.assertEqual(output["status"], "empty")
        self.assertEqual((output["data"]["assist"]["status"], output["data"]["assist"]["reason"]), ("budget_exhausted", "plan_image_budget"))
        self.assertIn("方案重新入库或转写版本更新后才重置", output["data"]["recovery_hint"])
        self.assertEqual(len(project.provider.calls), 2)
        transcriber = project.transcriber()
        self.assertEqual(project.services.jobs.charged(transcriber.ledger(transcriber.entry(), sha(project.document.data))), 2)

    def test_the_budget_is_counted_per_transcription_version(self) -> None:
        project = Project(self)
        transcriber = project.transcriber()
        entry, document = transcriber.entry(), sha(project.document.data)
        ledger = transcriber.ledger(entry, document)
        self.assertEqual(
            ledger, f"plan-images:{document[:24]}:{assist_tasks.PROMPT_VERSION}:{MODEL_IMAGE_VERSION}:{CHECK_VERSION}",
        )
        with mock.patch.object(plan_image_tools, "PLAN_IMAGE_MAX_CALLS", 2):
            self.assertEqual(project.read_images(image_id(TABLE))["status"], "ok")
            self.assertEqual(transcriber.calls_left(entry, document), 0)
            with mock.patch.object(plan_image_tools, "MODEL_IMAGE_VERSION", "edge1600-x2-jpeg"):
                self.assertNotEqual(transcriber.ledger(entry, document), ledger)
                self.assertEqual(transcriber.calls_left(entry, document), 2)
            with mock.patch.object(assist_tasks.PlanImageTranscribeTask, "check_version", "xc-next"):
                self.assertEqual(transcriber.calls_left(entry, document), 2)

    def test_a_second_read_that_does_not_come_back_stores_nothing_and_is_read_again(self) -> None:
        wall = [1_000_000.0]
        answers = [TABLE_ANSWER, TimeoutError("read timed out"), TABLE_ANSWER]
        project = Project(self, provider=scripted(answers), wall_clock=lambda: wall[0], cache=True)
        failed = project.read_images(image_id(TABLE))
        self.assertEqual((failed["status"], failed["data"]["assist"]["status"]), ("empty", "unavailable"))
        self.assertEqual(images_of(failed)[image_id(TABLE)]["reason"], SECOND_READ_FAILED)
        self.assertIn("这次转写未保存", failed["data"]["recovery_hint"])
        self.assertEqual(project.stream(), [])
        transcriber = project.transcriber()
        last = project.services.jobs.latest(transcriber.key(transcriber.entry(), sha(TABLE)))
        self.assertEqual((last.state, last.reason, last.calls), (FAILED, SECOND_READ_FAILED, 2))
        cooling = project.read_images(image_id(TABLE))
        self.assertEqual(cooling["data"]["assist"]["reason"], "failed_recently")
        self.assertEqual(len(project.provider.calls), 2)
        wall[0] += FAILURE_COOLDOWN_S + 1
        output = project.read_images(image_id(TABLE))
        self.assertEqual(output["status"], "ok", output)
        # The first read comes from the cache: only the second is sent again.
        self.assertEqual(len(project.provider.calls), 3)
        transcript = images_of(output)[image_id(TABLE)]["transcript"]
        self.assertEqual(transcript["read_check"], {"reads": 2, "places": 10, "agreed": 10, "all_uncertain": False})
        self.assertEqual(transcript["uncertain"], ["r3c4"])

    def test_a_second_read_the_budget_refuses_stores_nothing(self) -> None:
        def first_read(_request: Any) -> dict:
            plan_image_tools.PLAN_IMAGE_MAX_CALLS = 1  # another job took the last request meanwhile
            return TABLE_ANSWER

        project = Project(self, provider=scripted(first_read))
        with mock.patch.object(plan_image_tools, "PLAN_IMAGE_MAX_CALLS", 2):
            output = project.read_images(image_id(TABLE))
        self.assertEqual((output["data"]["assist"]["status"], output["data"]["assist"]["reason"]), ("budget_exhausted", "plan_image_budget"))
        self.assertEqual((len(project.provider.calls), project.stream()), (1, []))

    def test_a_transcript_read_once_where_two_were_due_is_read_again(self) -> None:
        project = Project(self)
        project.store(
            flags=[SECOND_READ_MISSING], read_check={"reads": 1, "places": 10, "agreed": 0, "all_uncertain": True},
        )
        self.assertEqual(project.read()["data"]["reading_coverage"]["embedded_images"], "not_transcribed")
        output = project.read_images(image_id(TABLE))
        self.assertEqual(output["data"]["assist"]["model_calls"], 2)
        self.assertEqual(images_of(output)[image_id(TABLE)]["transcript"]["read_check"]["all_uncertain"], False)
        self.assertEqual(len(project.stream()), 2)

    def test_a_transcript_compared_by_older_rules_is_compared_again_from_the_cache(self) -> None:
        project = Project(self, cache=True)
        self.assertEqual(project.read_images(image_id(TABLE))["status"], "ok")
        project.store(read_check={"reads": 2, "places": 10, "agreed": 10, "all_uncertain": False, "rule": "xc-2"})
        self.assertEqual(project.read()["data"]["reading_coverage"]["embedded_images"], "not_transcribed")
        again = project.read_images(image_id(TABLE))
        self.assertEqual(again["status"], "ok", again)
        self.assertEqual(len(project.provider.calls), 2)
        rules = [record["value"]["transcription"]["read_check"].get("rule") for record in project.stream()]
        self.assertEqual(rules, [CHECK_VERSION, "xc-2", CHECK_VERSION])

    def test_a_failed_job_cools_down_before_it_is_asked_again(self) -> None:
        wall = [1_000_000.0]
        project = Project(self, provider=scripted(lambda _request: "not json"), wall_clock=lambda: wall[0])
        first = project.read_images(image_id(TABLE))
        self.assertEqual(first["data"]["assist"]["status"], "unavailable")
        self.assertEqual(len(project.provider.calls), 1)
        cooling = project.read_images(image_id(TABLE))
        self.assertEqual(cooling["data"]["assist"]["reason"], "failed_recently")
        self.assertEqual(len(project.provider.calls), 1)
        wall[0] += FAILURE_COOLDOWN_S + 1
        project.read_images(image_id(TABLE))
        self.assertEqual(len(project.provider.calls), 2)
        self.assertEqual(project.stream(), [])

    def test_the_jobs_of_a_killed_process_are_submitted_again(self) -> None:
        hold = Hold()
        first = Project(self, provider=scripted(hold), wait_cap_s=0.05)
        self.addCleanup(hold.release.set)
        self.assertEqual(first.read_images(image_id(TABLE))["data"]["assist"]["status"], "running")
        self.assertTrue(hold.sent.wait(5.0))
        # What a killed process leaves: its journal says "running", no process holds the lock.
        tmp = tempfile.TemporaryDirectory(prefix="plan-images-killed-")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        shutil.copytree(first.root / "assist", root / "assist", ignore=shutil.ignore_patterns("locks"))
        second = Project(self, root=root, data=first.document.data)  # plan_docx() differs by the second it is made
        transcriber = second.transcriber()
        state, last = transcriber.status(transcriber.entry(), sha(TABLE))
        self.assertEqual((state, last.state, last.reason), ("new", INTERRUPTED, "process_ended"))
        output = second.read_images(image_id(TABLE))
        self.assertEqual(output["status"], "ok", output)
        self.assertEqual(output["data"]["assist"]["model_calls"], 2)
        # The request the killed process sent still counts against the plan.
        self.assertEqual(second.services.jobs.charged(transcriber.ledger(transcriber.entry(), sha(second.document.data))), 3)

    def test_a_picture_prepared_another_way_is_read_again(self) -> None:
        project = Project(self)
        project.store(image_version="edge1600-x2-jpeg")
        self.assertEqual(project.read()["data"]["reading_coverage"]["embedded_images"], "not_transcribed")
        transcriber = project.transcriber()
        key = transcriber.key(transcriber.entry(), sha(TABLE))
        with mock.patch.object(plan_image_tools, "MODEL_IMAGE_VERSION", "edge1600-x2-jpeg"):
            self.assertNotEqual(transcriber.key(transcriber.entry(), sha(TABLE)), key)
        output = project.read_images(image_id(TABLE))
        self.assertEqual(output["data"]["assist"]["model_calls"], 2)
        self.assertEqual(
            [record["value"]["transcription"]["image_version"] for record in project.stream()],
            ["edge1600-x2-jpeg", MODEL_IMAGE_VERSION],
        )


# --------------------------------------------------------------------------- the second read


def table_payload(rows: list[list[str]], free_text: tuple[str, ...] = ()) -> dict:
    return {"image_kind": "table", "rows": rows, "free_text": list(free_text), "illegible": False, "uncertain": []}


# Two reads of one plan's strength table as the model gave them: alike in every cell, but the
# note under the table is a ninth row in the first and two lines of text in the second.
STRENGTH_ROWS = [
    ["结构类别", "", "强度等级", "", "抗渗等级"],
    ["", "", "砼结构体系", "非结构构件", ""],
    ["地下构件", "垫层", "C15", "", "±0.0以下P8仅用于电梯基坑处"],
    ["", "基础", "C35", "", ""],
    ["上部结构", "基础顶面至标高7.750以下(含标高7.750)", "柱、剪力墙梁板C35", "", ""],
    ["", "标高7.750以上", "梁板柱C35", "", ""],
    ["圈梁,过梁,构造柱", "", "", "C25", ""],
    ["窗台梁,窗台板带", "", "", "C25", ""],
]
STRENGTH_FIRST = {
    "task": "plan.image_transcribe", "kind": "table",
    "rows": [*STRENGTH_ROWS, [
        "所有拌制混凝土的水泥,粗细骨料,水及其他的外加剂,必须进行严格的验收.其验收标准应符合<<混凝土结构工程施工质量验收规范>>GB 50204-2015.",
        "", "", "", "",
    ]],
    "free_text": [], "illegible": False, "uncertain": [],
}
STRENGTH_SECOND = {
    "task": "plan.image_transcribe", "kind": "table", "rows": STRENGTH_ROWS,
    "free_text": [
        "所有拌制混凝土的水泥,粗细骨料,水及其他的外添加剂,必须进行严格的验收.",
        "其验收标准应符合<<混凝土结构工程施工质量验收规范>>GB 50204-2015.",
    ],
    "illegible": False, "uncertain": ["t1"],
}


class SecondReadTests(unittest.TestCase):
    """A picture with text is read twice; what the two reads do not give alike is uncertain."""

    def read_twice(self, second: dict) -> dict:
        answers = [TABLE_ANSWER, second]
        self.project = Project(self, provider=scripted(lambda _request: answers.pop(0)))
        self.output = self.project.read_images(image_id(TABLE))
        self.assertEqual(self.output["status"], "ok", self.output)
        transcript = images_of(self.output)[image_id(TABLE)]["transcript"]
        self.assertEqual(transcript["rows"], TABLE_ANSWER["rows"])
        return transcript

    def test_a_cell_read_otherwise_the_second_time_is_uncertain(self) -> None:
        rows = [list(row) for row in TABLE_ANSWER["rows"]]
        rows[1][2] = "C25"
        transcript = self.read_twice({**TABLE_ANSWER, "rows": rows})
        self.assertEqual(transcript["uncertain"], ["r2c3", "r3c4"])
        self.assertEqual(transcript["read_check"], {"reads": 2, "places": 10, "agreed": 9, "all_uncertain": False})

    def test_reads_that_mostly_differ_leave_every_cell_uncertain(self) -> None:
        rows = [["结构类别", "", "强度等级", "抗渗等级"], ["地上构件", "垫层", "C25", "P6"], ["", "基础", "C30", ""]]
        transcript = self.read_twice({**TABLE_ANSWER, "rows": rows})
        self.assertEqual(transcript["read_check"], {"reads": 2, "places": 10, "agreed": 6, "all_uncertain": True})
        self.assertLessEqual(TABLE_WRITTEN, set(transcript["uncertain"]))
        self.assertIn("其中 1 张两遍读图出入大，整张列为看不清", self.output["summary"])
        # The table is placed twice on the page: two pictures, as the page counts them.
        self.assertIn("本页 2 张图片附模型转写（图片转写·待核对，非方案原文，不作校验）；其中 2 张两遍读得出入大，整张看不清", self.project.read()["summary"])
        found = self.project.search("电梯基坑")
        self.assertTrue(found["data"]["hits"][0]["uncertain"])
        self.assertIn("其中 1 条看不清", found["summary"])

    def test_a_picture_without_text_is_read_once(self) -> None:
        project = Project(self, provider=scripted(lambda _request: PHOTO_ANSWER))
        transcript = images_of(project.read_images(image_id(TABLE)))[image_id(TABLE)]["transcript"]
        self.assertEqual((transcript["image_kind"], len(project.provider.calls)), ("photo", 1))
        self.assertNotIn("read_check", transcript)

    def test_what_reads_alike(self) -> None:
        lines = ("标高 7.750", "构造柱、圈梁", "Ｃ３０", "北环路", "自动车间(在建)")
        other = ("标高 7750", "构造柱,圈梁", "C30", "北环路", "自动车间（在建）")
        payload, check = cross_checked(table_payload([], lines), table_payload([], other))
        self.assertEqual(payload["uncertain"], ["t1"])
        self.assertEqual(check, {"reads": 2, "places": 5, "agreed": 4, "all_uncertain": False, "rule": CHECK_VERSION})

    def assert_read_alike(self, differ: list[tuple[str, str]], alike: list[tuple[str, str]]) -> None:
        for pairs, agreed in ((differ, 0), (alike, 1)):
            for first, second in pairs:
                with self.subTest(first=first, second=second):
                    _payload, check = cross_checked(table_payload([], (first,)), table_payload([], (second,)))
                    self.assertEqual(check["agreed"], agreed)
                    _payload, check = cross_checked(table_payload([[first]]), table_payload([[second]]))
                    self.assertEqual(check["agreed"], agreed)

    def test_signs_and_marks_that_change_what_a_cell_says_count(self) -> None:
        differ = [
            ("-0.050", "0.050"), ("－0.050", "0.050"), ("−0.050", "0.050"), ("±0.000", "0.000"),
            ("10%", "10"), ("Φ12@200", "Φ12200"), ("3#楼", "3楼"), ("≥C30", "C30"), ("<0.2mm", "0.2mm"),
            ("1:100", "1100"), ("7.750", "7750"), ("1~3层", "1-3层"), ("≥600", "600"), ("+0.050", "0.050"),
            ("<0.2", "0.2"), ("≤0.2", "0.2"), ("<−0.2", "−0.2"), ("1,000", "1000"), ("3~5", "35"), ("1/2", "12"),
            ("1-1剖面", "11剖面"), ("M7.5", "M75"), ("C30", "C35"),
        ]
        alike = [
            ("−0.050", "-0.050"), ("－0.050", "-0.050"), ("–0.050", "-0.050"), ("- 0.050", "-0.050"),
            ("构造柱、圈梁", "构造柱,圈梁"), ("《混凝土规范》", "<<混凝土规范>>"), ("自动车间(在建)", "自动车间（在建）"),
            ("2.配合", "2 配合"), ("GB 50204-2015", "GB50204-2015"), ("Ｃ３０", "C30"), ("1，000", "1,000"),
            ("50％", "50%"), ("3～5", "3~5"), ("HRB400", "HRB 400"), ("Φ12@200", "φ12@200"), ("北环路——", "北环路"),
        ]
        self.assert_read_alike(differ, alike)

    def test_what_stands_between_two_digits_counts_however_written(self) -> None:
        differ = [
            ("1、2号楼", "12号楼"), ("1;2", "12"), ("Φ8@100(2)", "Φ8@1002"), ("Φ8@100/200(4)", "Φ8@100/2004"),
            ("1 2号楼", "12号楼"), ("第1、2、3层", "第123层"), ("1.5", "1,5"), ("1、2", "1.2"), ("1、2", "1-2"),
        ]
        alike = [
            ("1、2号楼", "1,2号楼"), ("1;2", "1、2"), ("Φ8@100(2)", "Φ8@100（2）"), ("Φ8@100(2)", "Φ8@100 (2)"),
            ("1 000", "1,000"), ("1, 000", "1,000"), ("1. 5", "1.5"), ("2 - 3", "2-3"), ("C 30", "C30"),
            ("≥ 600", "≥600"), ("No.1", "No1"),
        ]
        self.assert_read_alike(differ, alike)

    def test_a_cell_only_the_second_read_found_is_uncertain(self) -> None:
        first = table_payload([["A", "B", "C"], ["D", "E", ""]])
        payload, check = cross_checked(first, table_payload([["A", "B", "C"], ["D", "E", "F"]]))
        self.assertEqual((payload["uncertain"], check["all_uncertain"]), (["r2c3"], False))

    def test_a_note_under_the_table_in_one_read_only_leaves_the_rows_alike_agreed(self) -> None:
        first, second = (assist_tasks.transcript_payload(answer)[0] for answer in (STRENGTH_FIRST, STRENGTH_SECOND))
        payload, check = cross_checked(first, second)
        self.assertEqual(
            check,
            {"reads": 2, "places": 22, "agreed": 20, "all_uncertain": False, "rule": CHECK_VERSION, "shapes_differ": True},
        )
        self.assertEqual(payload["uncertain"], ["r9c1"])
        payload, check = cross_checked(second, first)
        self.assertEqual((check["places"], check["agreed"], check["all_uncertain"]), (22, 20, False))
        self.assertEqual(payload["uncertain"], ["t1", "t2"])

    def test_rows_lined_up_still_differ_by_a_digit_a_sign_or_a_swap(self) -> None:
        first = assist_tasks.transcript_payload(STRENGTH_FIRST)[0]
        changes = {
            (4, 3): "C30", (3, 5): "0.0以下P8仅用于电梯基坑处", (5, 2): "基础顶面至标高7.75以下(含标高7.750)",
            (6, 3): "梁板柱C35P6",
        }
        for (row, column), text in changes.items():
            rows = [list(cells) for cells in STRENGTH_ROWS]
            rows[row - 1][column - 1] = text
            with self.subTest(text=text):
                payload, check = cross_checked(first, assist_tasks.transcript_payload({**STRENGTH_SECOND, "rows": rows})[0])
                self.assertEqual((check["agreed"], check["all_uncertain"]), (19, False))
                self.assertEqual(payload["uncertain"], [assist_tasks.cell_ref(row, column), "r9c1"])
        rows = [list(cells) for cells in STRENGTH_ROWS]
        rows[2][2], rows[3][2] = "C35", "C15"
        payload, check = cross_checked(first, assist_tasks.transcript_payload({**STRENGTH_SECOND, "rows": rows})[0])
        self.assertEqual((check["agreed"], payload["uncertain"]), (18, ["r3c3", "r4c3", "r9c1"]))

    def test_the_row_below_a_row_only_one_read_has_is_uncertain(self) -> None:
        short = [["地下构件", "垫层", "C15"], ["", "基础", "C35"], ["上部结构", "柱", "C35"], ["", "梁板", "C30"]]
        long = [short[0], ["", "承台", "C35"], *short[1:]]
        payload, check = cross_checked(table_payload(short), table_payload(long))
        self.assertEqual((check["places"], check["agreed"], check["all_uncertain"]), (12, 10, False))
        self.assertEqual(payload["uncertain"], ["r2c2", "r2c3"])
        payload, check = cross_checked(table_payload(long), table_payload(short))
        self.assertEqual((check["places"], check["agreed"], check["all_uncertain"]), (12, 10, False))
        self.assertEqual(payload["uncertain"], ["r2c2", "r2c3", "r3c2", "r3c3"])

    def test_tables_read_in_another_shape_leave_every_place_uncertain(self) -> None:
        first = table_payload([["A", "B"], ["C", "D"]], ("E",))
        payload, check = cross_checked(first, {**table_payload([], ("E", "D", "C", "B", "A")), "image_kind": "drawing"})
        self.assertEqual(
            check,
            {"reads": 2, "places": 5, "agreed": 1, "all_uncertain": True, "rule": CHECK_VERSION, "shapes_differ": True},
        )
        self.assertEqual(payload["uncertain"], ["r1c1", "r1c2", "r2c1", "r2c2", "t1"])
        _payload, check = cross_checked(first, table_payload([["A", "B", "X"], ["C", "D", "Y"]], ("E",)))
        self.assertEqual((check["all_uncertain"], check.get("shapes_differ")), (True, True))

    def test_values_moved_between_rows_are_caught_past_an_empty_column(self) -> None:
        first = table_payload([["地下构件", "垫层", "C15"], ["", "基础", "C35"]])
        swapped = table_payload([["地下构件", "垫层", "C35", ""], ["", "基础", "C15", ""], ["", "", "", ""]])
        payload, check = cross_checked(first, swapped)
        self.assertEqual((check["agreed"], check["all_uncertain"]), (3, True))
        self.assertNotIn("shapes_differ", check)
        self.assertEqual(payload["uncertain"], ["r1c1", "r1c2", "r1c3", "r2c2", "r2c3"])
        same = table_payload([["地下构件", "垫层", "C15", ""], ["", "基础", "C35", ""], ["", "", "", ""]])
        payload, check = cross_checked(first, same)
        self.assertEqual((payload["uncertain"], check["agreed"], check["all_uncertain"]), ([], 5, False))

    def test_what_the_second_read_doubted_stays_in_doubt(self) -> None:
        first = table_payload([["A", "B"], ["C", "D"]], ("E", "F"))
        second = {**table_payload([["A", "B"], ["C", "D"]], ("F", "E")), "uncertain": ["r2c1", "t1"], "illegible": True}
        payload, check = cross_checked(first, second)
        self.assertEqual((payload["uncertain"], check["agreed"], check["all_uncertain"]), (["r2c1", "t2"], 6, False))
        self.assertTrue(payload["illegible"])
        payload, _check = cross_checked({**first, "illegible": True, "uncertain": ["r1c2"]}, table_payload(first["rows"], ("E", "F")))
        self.assertEqual((payload["uncertain"], payload["illegible"]), (["r1c2"], True))


# --------------------------------------------------------------------------- prewarm


class PrewarmTests(unittest.TestCase):
    def test_prewarm_submits_the_eligible_pictures_not_read_yet(self) -> None:
        project = Project(self)
        project.store()
        submitted = prewarm_images_now(project.transcriber())
        self.assertEqual(sorted(view.scope["image_id"] for view in submitted), sorted([image_id(CHART), image_id(PICTURE_GIF)]))
        self.assertEqual({view.origin for view in submitted}, {ORIGIN_PREWARM})
        project.wait_jobs()
        self.assertEqual(len(project.provider.calls), 4)
        self.assertEqual(prewarm_images_now(project.transcriber()), [])
        self.assertEqual(project.read()["data"]["reading_coverage"]["embedded_images"], "transcribed_by_model")

    def test_prewarm_spends_the_plan_budget_to_the_last_pair_of_reads(self) -> None:
        project = Project(self)
        project.store()
        with mock.patch.object(plan_image_tools, "PLAN_IMAGE_MAX_CALLS", 4):
            submitted = prewarm_images_now(project.transcriber())
        self.assertEqual(sorted(view.scope["image_id"] for view in submitted), sorted([image_id(CHART), image_id(PICTURE_GIF)]))
        self.assertEqual({view.state for view in submitted}, {COMPLETED})
        self.assertEqual(len(project.provider.calls), 4)

    def test_prewarm_reads_one_picture_at_a_time(self) -> None:
        flight = InFlight()
        project = Project(self, provider=scripted(flight))
        submitted = prewarm_images_now(project.transcriber())
        self.assertEqual([view.state for view in submitted], [COMPLETED] * 3)
        self.assertEqual((len(project.provider.calls), flight.most), (6, 1))

    def test_switched_off_nothing_is_submitted(self) -> None:
        project = Project(self, settings=OFF)
        self.assertIsNone(prewarm_plan_images(project.services, project.inbox))
        self.assertEqual(prewarm_images_now(project.transcriber()), [])
        self.assertIsNone(project.services._jobs)
        self.assertEqual(project.provider.calls, [])

    def test_the_runtime_prewarms_only_where_a_long_lived_process_turned_it_on(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="plan-images-runtime-")
        self.addCleanup(tmp.cleanup)
        runtime = ProjectRuntime.initialize(Path(tmp.name) / "project", PROJECT)
        self.addCleanup(runtime.close)
        enable_assist_prewarm(False)
        self.assertIsNone(runtime.prewarm_plan_images())
        enable_assist_prewarm()
        self.addCleanup(enable_assist_prewarm, False)
        with mock.patch.object(plan_image_tools, "prewarm_plan_images", side_effect=RuntimeError("boom")):
            with self.assertLogs("cdm_ir.vnext.runtime", level="WARNING"):
                self.assertIsNone(runtime.prewarm_plan_images())
        with mock.patch.object(plan_image_tools, "prewarm_plan_images", return_value=None) as prewarm:
            runtime.prewarm_plan_images(["inbox:reference:a"])
        self.assertEqual(prewarm.call_args.kwargs["entry_ids"], ["inbox:reference:a"])


# --------------------------------------------------------------------------- governance


class GovernanceTests(unittest.TestCase):
    def test_only_plan_read_images_holds_the_model_and_no_plan_tool_a_writer(self) -> None:
        project = Project(self)
        executors = plan_executors(plan_inbox=project.inbox, image_reads=plan_image_reads(project.services))
        writers = (ProposalBook, AppendOnlyJsonlStore, TranscriptWriter)
        for capability_id in ("plan.read", "plan.search"):
            with self.subTest(capability_id):
                self.assertFalse(reaches_model(executors[capability_id]))
                self.assertFalse(reaches(executors[capability_id], writers))
        self.assertTrue(reaches_model(plan_image_executors(project.services)[PLAN_READ_IMAGES_ID]))

    def test_the_spec_writes_no_ground(self) -> None:
        spec = plan_read_images_spec()
        self.assertFalse(spec.deterministic)
        self.assertNotIn(spec.capability_id, APPROVED_GROUND_WRITERS)
        self.assertFalse({token.lower() for token in spec.emits} & GROUND_EMIT_TOKENS)
        self.assertEqual(spec.derivation_outputs, ("none",))
        self.assertEqual(spec.input_schema["properties"]["image_ids"]["maxItems"], 8)
        self.assertIn(spec, [row for row, _d, _e in _catalog_specs()])


# --------------------------------------------------------------------------- the agent turn


class AgentTurnTests(unittest.TestCase):
    """The Python harness (``cdm_ir.vnext.cli run``) takes text about pictures and still
    refuses media itself."""

    def runtime(self, data: bytes | None = None) -> tuple[ProjectRuntime, str]:
        tmp = tempfile.TemporaryDirectory(prefix="plan-images-turn-")
        self.addCleanup(tmp.cleanup)
        runtime = ProjectRuntime.initialize(Path(tmp.name) / "project", PROJECT)
        self.addCleanup(runtime.close)
        runtime.layout.ground.parent.mkdir(parents=True, exist_ok=True)
        runtime.layout.ground.touch()
        runtime.index_ground()
        if data is None:
            return runtime, ""
        record = register_inbox_bytes(runtime.layout, data, filename="concrete-plan.docx", kind="reference")
        return runtime, str(record["entry_id"])

    def turn(self, runtime: ProjectRuntime, skills: tuple[str, ...], script: list[dict]) -> Any:
        header = RequestHeader(
            request_id="request:t1", session_id="t1", goal="方案里混凝土强度等级是多少",
            scope=SCOPE, skill_ids=skills, allowed_object_types=(),
        )
        with mock.patch.dict(os.environ, {"CDM_IR_REAL_LLM_DISABLED": "1"}):
            os.environ.pop("CDM_IR_ASSIST", None)
            return runtime.run_supervisor(
                header, provider=TurnScript(script), model_config=ModelConfig(provider="scripted", model="scripted"),
            )

    def tool_results(self, runtime: ProjectRuntime) -> list[dict]:
        rows = [json.loads(line) for line in runtime.layout.events.read_text(encoding="utf-8").splitlines() if line]
        return [row["payload"]["tool_result"] for row in rows if row["event_type"] == "tool_result"]

    def test_every_constitution_capability_has_a_schema_the_harness_takes(self) -> None:
        runtime, _entry = self.runtime()
        allowed = SkillRegistry.builtin().get("constitution.grounded").allowed_capabilities
        schemas = CapabilityToolPort(runtime.capability_registry()).schemas(allowed)
        self.assertIn(PLAN_READ_IMAGES_ID, {schema.name for schema in schemas})

    def test_a_turn_under_the_constitution_alone_runs(self) -> None:
        runtime, _entry = self.runtime()
        result = self.turn(runtime, ("constitution.grounded",), [{"status": "unknown", "answer": "未找到。", "citations": []}])
        self.assertEqual(result.stop_reason, StopReason.EVIDENCE_INSUFFICIENT)

    def test_a_plan_check_turn_reads_a_plan_with_pictures(self) -> None:
        runtime, entry = self.runtime(plan_docx())
        call = {"call_id": "c1", "tool_name": "plan.read", "arguments": {"inbox_entry_id": entry, "offset": 0, "limit": 20}}
        script = [{"tool_calls": [call]}, {"status": "unknown", "answer": "未找到。", "citations": []}]
        result = self.turn(runtime, ("constitution.grounded", "task.plan_check"), script)
        self.assertEqual(result.stop_reason, StopReason.EVIDENCE_INSUFFICIENT)
        [read] = self.tool_results(runtime)
        self.assertTrue(read["ok"], read)
        self.assertTrue(read["output"]["result"]["data"]["images"])

    def test_the_guard_takes_what_the_plan_tools_say_and_refuses_media(self) -> None:
        project = Project(self)
        project.store()
        for output in (project.read(), project.search("电梯基坑"), project.read_images(image_id(CHART))):
            reject_media({"result": output})
        media = (
            b"\x89PNG", "data:image/png;base64,AAAA", {"image_url": {"url": "https://example.invalid/a.png"}},
            {"input_image": "file-1"}, {"content": [{"type": "input_image", "file_id": "f"}]},
            [{"type": "image_url"}], {"audio": "x"},
        )
        for value in media:
            with self.subTest(media=repr(value)[:40]):
                with self.assertRaises(ValueError):
                    reject_media(value)


# --------------------------------------------------------------------------- replay


class ReplayTests(unittest.TestCase):
    """A real deepseek-flash answer on a made-up table (``table.png``), replayed. One read was
    recorded, so the picture is read once here; ``SecondReadTests`` cover the second read."""

    def test_the_recorded_answer_runs_through_the_tool(self) -> None:
        picture = (FIXTURES / "table.png").read_bytes()
        document = Document()
        document.add_paragraph("一、工程概况", style="Heading 1")
        document.add_paragraph("1.3 混凝土概况", style="Heading 2")
        document.add_paragraph(TABLE_INTRO)
        document.add_picture(io.BytesIO(picture), width=Cm(14))
        data = docx_bytes(document)
        [anchor] = parse_docx_bytes(data, entry_id=ENTRY).image_anchors
        [recorded] = [json.loads(path.read_text(encoding="utf-8")) for path in FIXTURES.glob("*/*.json")]
        if sha(model_image(anchor, picture)[0]) not in recorded["image_sha256"]:
            self.skipTest("this Pillow prepares table.png otherwise: the recorded request is not the one sent")
        provider = ReplayProvider(FIXTURES, model="deepseek-flash", backend="deepseek")
        project = Project(self, data=data, provider=provider)
        with mock.patch.object(plan_image_tools, "needs_second_read", return_value=False):
            output = project.read_images(image_id(picture))
        self.assertEqual(output["status"], "ok", output)
        self.assertEqual(len(provider.calls), 1)
        transcript = images_of(output)[image_id(picture)]["transcript"]
        self.assertEqual((transcript["image_kind"], transcript["label"]), ("table", TRANSCRIPT_LABEL))
        cells = {cell for row in transcript["rows"] for cell in row}
        self.assertTrue({"垫层", "C20", "C30", "构造柱、圈梁"} <= cells, cells)
        self.assertTrue(any("水池底板" in cell for cell in cells), cells)
        [hit] = project.search("水池底板")["data"]["hits"]
        self.assertEqual((hit["match"], hit["image_id"]), ("image_transcript", image_id(picture)))
        never_checked(self, output)

    def test_the_fixtures_hold_no_credentials(self) -> None:
        samples = sorted(FIXTURES.glob("*/*.json"))
        self.assertTrue(samples)
        for path in samples:
            text = path.read_text(encoding="utf-8")
            with self.subTest(sample=path.name):
                self.assertIsNone(re.search(r"sk-[A-Za-z0-9]{8,}|Bearer\s|Authorization|api[_-]?key", text, re.IGNORECASE))
                self.assertEqual(json.loads(text)["task"], TRANSCRIBE_TASK_ID)


if __name__ == "__main__":
    unittest.main()
