"""plan.intake writer + plan.* read tools. Envelope-shaped; cross_check does not write Ground."""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import unicodedata
from io import BytesIO
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote
from zipfile import BadZipFile, ZipFile

from cdm_ir.capabilities.envelope import (
    PLAN_DATA_PROPERTIES,
    empty_counts,
    empty_refs,
    host_rendered_bytes,
    wrap_empty,
    wrap_error,
    wrap_ok,
    wrap_truncated,
)
from cdm_ir.capabilities.drawing_scope import (
    DRAWING_IDS_FIELD,
    DrawingScope,
    DrawingScopeError,
    elsewhere_hints,
    elsewhere_warning,
    resolve_drawing_scope,
    scope_error as drawing_scope_error,
)
from cdm_ir.capabilities.paging import INLINE_BUDGET, limit_warnings
from cdm_ir.ground.index.sqlite_index import fact_drawing_key
from cdm_ir.review.evidence_boxes import drawing_catalog
from cdm_ir.kernel.contracts import RecordScope, canonical_hash, stable_id
from cdm_ir.plan.cross_check import (
    FINDING_STATUSES,
    SEVERITIES,
    cross_check_params,
    status_severity_matrix,
    summary_counts,
)
from cdm_ir.plan.chapter_tree import PLAN_PARSE_VERSION, section_trails
from cdm_ir.plan.extractors import extract_plan_params
from cdm_ir.plan.claims import extract_structure_plan_claims
from cdm_ir.plan.headings import compact_text, parse_heading_number
from cdm_ir.plan.image_transcripts import (
    DISABLED,
    MAX_IMAGE_IDS,
    NOT_RUN,
    OMITTED,
    READ_IMAGES_ID,
    TRANSCRIBE_TASK_ID,
    TRANSCRIPT_LABEL,
    TRANSCRIPTS_WARNING,
    UNAVAILABLE,
)
from cdm_ir.plan.images import ELIGIBLE, SKIPPED_DECORATIVE, UNSUPPORTED_FORMAT, anchor_block, unique_images
from cdm_ir.plan.inbox import (
    InboxDocument,
    LayoutPlanInbox,
    MemoryPlanInbox,
    PlanInboxPort,
    parse_inbox_document,
    parse_inbox_document_cached,
)
from cdm_ir.plan.normalize import discipline_from_text, normalize_plan_text
from cdm_ir.plan.reading_notes import NotedTopics, reading_notes
from cdm_ir.plan.rules import PARAM_TYPES, canonicalize_param_type

logger = logging.getLogger(__name__)

CARD_LIMIT = 20
PLAN_READ_LIMIT_MAX = 50
SEARCH_QUOTE_LIMIT = 240
# A body quote must fit review.findings.record plan_anchor.quote (maxLength 200) as-is.
BODY_QUOTE_LIMIT = 200
SEARCH_LABEL_LIMIT = 16
IMAGE_ANCHOR_LIMIT = 10
IMAGE_CONTEXT_CHARS = 40
UNSEARCHED_LIST_LIMIT = 5
_SENTENCE_BREAKS = "。；;！!？?"
# Applied after normalize_plan_text, which has already turned ，；：／ into , ; : /.
_TERM_BREAKS = re.compile(r"[\s,、;:/]+")
_MEMBER_SHAPE = re.compile(r"([A-Za-z]+)-?0*(\d+)([A-Za-z]?)")
PICTURES_UNCHECKED_ANSWER = "方案文字未写，图片内容未核对"
# plan.read warnings: the agent repeats them as they stand, so sentences rather than codes.
IMAGES_NOT_READ_WARNING = "方案中的嵌入图片或图形未转写，本次只读了文字和表格，图中内容未核对。"
IMAGES_PARTLY_READ_WARNING = "方案中的嵌入图片或图形未全部转写，未转写部分的内容未核对。"
# Text-box lines of a drawn figure: plan text, read as written, the drawing around it not read.
FIGURE_TEXT_LABEL = "图形内文本框文字"
FIGURE_PAGE_LINES = 40  # lines one plan.read figure block carries; plan.search reads them all
# Rendered bytes of image transcripts one plan.read page carries; the rest are omitted.
TRANSCRIPT_PAGE_BYTES = 16_000
TRANSCRIPT_HEADER_CHARS = 120
ASSIST_NOT_WIRED = "assist_not_wired"
PLAN_READ_DATA_PROPERTIES: dict[str, Any] = {
    **PLAN_DATA_PROPERTIES,
    "reading_notes": {
        "type": "array",
        "items": {
            "type": "object",
            "required": ["topic", "note"],
            "properties": {"topic": {"type": "string"}, "note": {"type": "string"}},
        },
    },
}
_BODY_HIT_HINTS = (
    {"tool": "plan.read", "why": "按 section_path 读命中段的上下文"},
    {"tool": "plan.locate", "why": "为命中段落找图纸候选证据"},
)
_UNSEARCHED_HINTS = (
    {"tool": "plan.read", "why": "试读方案原文；仍读不到就如实说原文不可读，不得说方案未写"},
)
_NO_PARAMS_HINTS = (
    {"tool": "plan.read", "why": "逐段读方案原文，按审查流程找问题"},
    {"tool": "plan.search", "why": "按词检索方案正文，引用 quote 与 section_path"},
    {"tool": "plan.locate", "why": "为方案段落找图纸候选证据"},
)
PLAN_FACT_QUERY_LIMIT = 5000
PLAN_FACT_KINDS = frozenset({
    "plan_doc",
    "plan_section",
    "plan_param",
    "plan_structure_claim",
    "plan_claim_coverage",
})
INTAKE_ID = "plan.intake"
INCOMPLETE_INDEX_MESSAGE = "Ground 索引不支持完整扫描，拒绝返回可能截断的方案结果。"
STALE_PARSE_WARNING = (
    "stale_plan_parse: 该方案的入库结果来自旧版解析器，章节号可能不准；"
    "以 plan.read 的 section_path 为准，重新入库后自动更新。"
)


class IncompletePlanIndexError(RuntimeError):
    pass


def plan_executors(
    index: Any | None = None,
    *,
    plan_inbox: PlanInboxPort | None = None,
    image_reads: Any | None = None,
    compiler_outputs_dir: Any | None = None,
) -> dict[str, Callable[..., Any]]:
    """``image_reads``: the stored image transcripts and their switch (``PlanImageReads``),
    read only; without it plan.read and plan.search show no transcript. ``compiler_outputs_dir``
    gives the drawing catalog plan.cross_check resolves ``drawing_ids`` against."""

    inbox = plan_inbox if plan_inbox is not None else PlanInboxPort()
    return {
        INTAKE_ID: make_plan_intake_executor(inbox),
        "plan.list": make_plan_list_executor(index),
        "plan.read": make_plan_read_executor(inbox, image_reads=image_reads),
        "plan.sections": make_plan_sections_executor(index),
        "plan.search": make_plan_search_executor(index, plan_inbox=inbox, image_reads=image_reads),
        "plan.cross_check": make_plan_cross_check_executor(index, compiler_outputs_dir=compiler_outputs_dir),
        "plan.annotate_review": make_plan_annotation_executor(index, inbox),
    }


def make_plan_read_executor(inbox: PlanInboxPort, *, image_reads: Any | None = None):
    """Let the model read verbatim plan paragraphs without semantic extraction.

    The page's pictures come as image blocks in ``data.images`` (§3.9). While
    plan.image_transcribe is on, each carries its stored transcript, labelled
    图片转写·待核对; plan.read never calls a model. A page whose paragraphs are in
    a reading topic carries the topic's note in ``data.reading_notes``, once per
    session (``cdm_ir.plan.reading_notes``)."""

    noted = NotedTopics()

    def execute_plan_read(
        parameters: Mapping[str, Any], context: Any,
    ) -> dict[str, Any]:
        allowed = {"inbox_entry_id", "offset", "limit", "section"}
        unknown = sorted(set(parameters) - allowed)
        if unknown:
            return wrap_error(
                "plan.read", "invalid_args", "plan.read 包含未知字段。",
                details={"unknown": unknown, "allowed": sorted(allowed)},
            )
        inbox_entry_id = str(parameters.get("inbox_entry_id") or "").strip()
        if not inbox_entry_id:
            return wrap_error("plan.read", "invalid_args", "缺少 inbox_entry_id。")
        try:
            offset = int(parameters.get("offset") or 0)
            limit = int(parameters.get("limit") or PLAN_READ_LIMIT_MAX)
        except (TypeError, ValueError):
            return wrap_error(
                "plan.read", "invalid_args", "offset 和 limit 必须是整数。",
            )
        if offset < 0 or limit < 1:
            return wrap_error(
                "plan.read", "invalid_args",
                f"offset 必须为非负整数，limit 必须在1～{PLAN_READ_LIMIT_MAX}之间。",
            )
        requested_limit, limit = limit, min(limit, PLAN_READ_LIMIT_MAX)
        document = inbox.get_document(inbox_entry_id)
        if document is None:
            return wrap_error(
                "plan.read", "not_found", f"未知 inbox_entry_id：{inbox_entry_id}。",
            )
        try:
            parsed = parse_inbox_document_cached(document)
        except Exception as error:
            return wrap_error(
                "plan.read", "precondition_missing", "原始方案文档无法读取。",
                details={"reason": str(error)},
            )
        section_path = _section_path_of(parsed, str(parameters.get("section") or ""))
        in_section = _section_scope(parsed, section_path) if section_path else None
        paragraphs = [
            item for item in parsed.paragraphs
            if in_section is None or item.section_path in in_section
        ]
        page_rows = paragraphs[offset:offset + limit]
        next_offset = offset + len(page_rows)
        if next_offset >= len(paragraphs):
            next_offset = None
        opening = offset == 0 and in_section is None
        images = _page_images(parsed, page_rows, opening=opening, image_reads=image_reads)
        figures = list(getattr(parsed, "figures", None) or ())
        page_figures = _page_figures(parsed, page_rows, opening=opening)
        images_after = _images_after(parsed, images.transcribed)
        chunks = []
        for item in page_rows:
            chunk = {
                "chunk_id": f"{inbox_entry_id}#paragraph:{item.paragraph_id}",
                "paragraph_id": item.paragraph_id,
                "section_path": item.section_path,
                "section": item.section_label or item.section_path,
                "source": item.source,
                "text": item.text,
                "char_start": item.char_start,
                "char_end": item.char_end,
            }
            if item.paragraph_id in images_after:
                chunk["images_after"] = True
            chunks.append(chunk)
        embedded_media_count = _embedded_media_count(document)
        trails = section_trails(parsed)
        notes = reading_notes(
            ((item.text, trails.get(item.section_path) or item.section_label or "") for item in page_rows),
            session_ref=str(getattr(context, "session_ref", "") or "").strip(),
            noted=noted,
        )
        page_paths = list(dict.fromkeys(item.section_path for item in page_rows if item.section_path))
        counts = empty_counts(
            total=len(paragraphs),
            returned=len(chunks),
            truncated=next_offset is not None,
        )

        def respond() -> dict[str, Any]:
            embedded_images = images.coverage(embedded_media_count, len(figures))
            reading_warnings = [
                *limit_warnings(
                    requested_limit, PLAN_READ_LIMIT_MAX,
                    more=f"继续读请用 offset = {next_offset}。" if next_offset is not None else "",
                ),
                *parsed.warnings,
            ]
            if (embedded_media_count or figures) and embedded_images != "transcribed_by_model":
                reading_warnings.append(
                    IMAGES_PARTLY_READ_WARNING if embedded_images == "partially_transcribed" else IMAGES_NOT_READ_WARNING
                )
            if images.shown():
                reading_warnings.append(TRANSCRIPTS_WARNING)
            reading_coverage: dict[str, Any] = {
                "text_and_tables": parsed.parse_status,
                "embedded_media_count": embedded_media_count,
                "embedded_images": embedded_images,
            }
            if images.counts:
                reading_coverage["image_counts"] = dict(images.counts)
            if figures:
                reading_coverage["figure_counts"] = _figure_counts(figures)
            data: dict[str, Any] = {
                "inbox_entry_id": inbox_entry_id,
                "stored_name": document.stored_name,
                "original_name": document.original_name,
                "parse_status": parsed.parse_status,
                "chunks": chunks,
                "sections": [{"path": path, "trail": trails.get(path, path)} for path in page_paths],
                "page": {
                    "offset": offset,
                    "limit": limit,
                    "returned": len(chunks),
                    "next_offset": next_offset,
                    "total": len(paragraphs),
                },
                "reading_policy": "source_grounded_document_text_not_structured_plan_facts",
                "reading_coverage": reading_coverage,
            }
            if images.blocks:
                data["images"] = images.blocks
            if page_figures:
                data["figures"] = page_figures
            assist = images.assist_block()
            if assist is not None:
                data["assist"] = assist
            if notes:
                data["reading_notes"] = notes
            summary = (
                f"模型原文阅读：{document.original_name} 共 {len(paragraphs)} 个文本段，"
                f"本轮返回 {len(chunks)} 个。{images.summary()}{_figures_summary(page_figures)}"
            )
            next_hints = images.hints(inbox_entry_id)
            if not chunks:
                if paragraphs:
                    summary = (
                        f"模型原文阅读：{document.original_name} 共 {len(paragraphs)} 个文本段，"
                        f"offset {offset} 已超出末尾，本轮没有内容。"
                    )
                return wrap_empty(
                    "plan.read", summary, data, total=len(paragraphs), warnings=reading_warnings,
                )
            if next_offset is not None:
                return wrap_truncated(
                    "plan.read", summary, data, counts=counts,
                    page={
                        "page": (offset // limit) + 1,
                        "limit": limit,
                        "next": next_offset,
                    },
                    warnings=reading_warnings,
                    next_hints=next_hints,
                )
            return wrap_ok(
                "plan.read", summary, data, counts=counts,
                warnings=reading_warnings,
                next_hints=next_hints,
            )

        envelope = respond()
        while host_rendered_bytes(envelope) > INLINE_BUDGET and images.omit_last():
            envelope = respond()
        return envelope

    execute_plan_read.capability_id = "plan.read"
    execute_plan_read.enabled = True
    execute_plan_read.read_only = True
    execute_plan_read.deterministic = True
    return execute_plan_read


_LEADING_SECTION_PATH = re.compile(r"^\s*(\d+(?:\.\d+)*)")


def _section_path_of(parsed: Any, raw: str) -> str:
    """Section path for a path ("3.1"), heading ("3.1混凝土质量要求", "三、施工部署") or trail."""

    text = str(raw or "").strip()
    if not text or any(section.path == text for section in parsed.sections):
        return text
    key = compact_text(text)
    for section in parsed.sections:
        names = (section.label, section.trail, section.title)
        if any(name and compact_text(name) == key for name in names):
            return section.path
    number = parse_heading_number(text.rsplit("/", 1)[-1])
    if number is not None:
        path = ".".join(str(item) for item in number.number)
        if any(section.path == path for section in parsed.sections):
            return path
    match = _LEADING_SECTION_PATH.match(text)
    return match.group(1) if match else text


def _section_scope(parsed: Any, path: str) -> set[str]:
    """The section and every section nested under it."""

    wanted = {path}
    for section in parsed.sections:
        if section.parent_path in wanted or section.path.startswith(f"{path}."):
            wanted.add(section.path)
    return wanted


def _embedded_media_count(document: InboxDocument) -> int:
    if document.suffix != ".docx":
        return 0
    try:
        with ZipFile(BytesIO(document.data)) as archive:
            return sum(
                1 for name in archive.namelist()
                if name.startswith("word/media/") and not name.endswith("/")
            )
    except (BadZipFile, OSError):
        return 0


def _image_switch(image_reads: Any | None) -> str | None:
    """None while stored image transcripts are shown, else why not."""

    return ASSIST_NOT_WIRED if image_reads is None else image_reads.switch()


def _section_labels(parsed: Any) -> dict[str, str]:
    labels: dict[str, str] = {}
    for section in parsed.sections:
        labels.setdefault(section.path, section.label or section.path)
    return labels


@dataclass
class _PageImages:
    """The pictures one plan.read page places (§3.9): a position block each and, while the
    transcription task is on (``switch`` None), its stored transcript. ``counts`` are the
    whole document's distinct pictures."""

    switch: str | None
    blocks: list[dict[str, Any]] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)
    # sha256 of the document's pictures with a stored transcript (shown on this page or not).
    transcribed: set[str] = field(default_factory=set)
    # Why plan.read_images can have nothing transcribed now (e.g. real_llm_disabled).
    blocked: str | None = None

    def shown(self) -> list[dict[str, Any]]:
        return [block for block in self.blocks if block.get("transcript")]

    def coverage(self, media_count: int, figures: int = 0) -> str:
        """``figures``: drawn figures holding text no transcript covers; with any, the
        pictures' transcripts are never the whole of what the plan shows."""

        if self.switch is None and self.counts:
            transcribed = self.counts.get("transcribed", 0)
            if (
                transcribed and transcribed >= self.counts[ELIGIBLE]
                and not self.counts[UNSUPPORTED_FORMAT] and not figures
            ):
                return "transcribed_by_model"
            if transcribed:
                return "partially_transcribed"
        return "not_transcribed" if media_count or figures else "none_detected"

    def to_read(self) -> list[str]:
        """Page images plan.read_images can transcribe (not_run) or show in full (omitted)."""

        wanted = (NOT_RUN, OMITTED)
        ids = [block["image_id"] for block in self.blocks if block.get("transcript_status") in wanted]
        return list(dict.fromkeys(ids))

    def omit_last(self) -> bool:
        """Leave out the page's last shown transcript; False when none is left."""

        for block in reversed(self.blocks):
            if block.get("transcript"):
                block.update(transcript=None, transcript_status=OMITTED, reason="response_size")
                return True
        return False

    def assist_block(self) -> dict[str, Any] | None:
        if self.switch is not None or not (self.shown() or self.to_read()):
            return None
        refs = [block["transcript"]["proposal_ref"] for block in self.shown()]
        block: dict[str, Any] = {
            "status": "applied" if refs else NOT_RUN,
            "task": TRANSCRIBE_TASK_ID,
            "label": TRANSCRIPT_LABEL,
        }
        if refs:
            block["proposal_refs"] = list(dict.fromkeys(refs))
        return block

    def summary(self) -> str:
        if self.switch is not None:
            return ""
        parts = []
        shown = len(self.shown())
        if shown:
            parts.append(f"本页 {shown} 张图片附模型转写（{TRANSCRIPT_LABEL}，非方案原文，不作校验）")
            whole = sum(
                1 for block in self.shown() if (block["transcript"].get("read_check") or {}).get("all_uncertain")
            )
            if whole:
                parts.append(f"其中 {whole} 张两遍读得出入大，整张看不清")
        by_status = [block.get("transcript_status") for block in self.blocks]
        if by_status.count(NOT_RUN):
            parts.append(f"{by_status.count(NOT_RUN)} 张图片尚未转写")
        if by_status.count(UNAVAILABLE):
            parts.append(f"{by_status.count(UNAVAILABLE)} 张图片尚未转写，现在调不了模型")
        if by_status.count(OMITTED):
            parts.append(f"{by_status.count(OMITTED)} 张图片的转写因篇幅未列出")
        if not parts:
            return ""
        tail = f"，可用 {READ_IMAGES_ID}" if self.to_read() else ""
        return "；".join(parts) + tail + "。"

    def hints(self, inbox_entry_id: str) -> list[dict[str, Any]] | None:
        ids = self.to_read() if self.switch is None else []
        if not ids:
            return None
        return [{
            "tool": READ_IMAGES_ID,
            "why": f"本页图片内容需要时转写或读全（结果为{TRANSCRIPT_LABEL}）",
            "args": {"inbox_entry_id": inbox_entry_id, "image_ids": ids[:MAX_IMAGE_IDS]},
        }]


def _page_images(parsed: Any, page_rows: list[Any], *, opening: bool, image_reads: Any | None) -> _PageImages:
    """The image blocks of the pictures after ``page_rows``; ``opening`` adds those before
    the first paragraph (the page starts the document)."""

    anchors = list(getattr(parsed, "image_anchors", None) or ())
    found = _PageImages(switch=_image_switch(image_reads) if anchors else ASSIST_NOT_WIRED)
    if not anchors:
        return found
    distinct = unique_images(anchors)
    counts = {"body": len(distinct), ELIGIBLE: 0, SKIPPED_DECORATIVE: 0, UNSUPPORTED_FORMAT: 0}
    for anchor in distinct:
        counts[anchor.status] = counts.get(anchor.status, 0) + 1
    transcripts: dict[str, Any] = {}
    if found.switch is None:
        found.blocked = image_reads.transcription_blocked()
        for anchor in distinct:
            if anchor.status == ELIGIBLE and (stored := image_reads.transcript(anchor.sha256)) is not None:
                transcripts[anchor.sha256] = stored
        counts["transcribed"] = len(transcripts)
    found.counts = counts
    found.transcribed = set(transcripts)
    labels = _section_labels(parsed)
    page_ids = {item.paragraph_id for item in page_rows}
    room = TRANSCRIPT_PAGE_BYTES
    for anchor in anchors:
        if not (anchor.after_paragraph_id in page_ids or (opening and not anchor.after_paragraph_id)):
            continue
        block = anchor_block(anchor, labels.get(anchor.section_path, ""))
        stored = transcripts.get(anchor.sha256)
        if anchor.status != ELIGIBLE:
            block.update(transcript=None, transcript_status=anchor.status, reason=anchor.reason)
        elif found.switch is not None:
            block.update(transcript=None, transcript_status=DISABLED, reason=found.switch)
        elif stored is None and found.blocked is not None:
            block.update(transcript=None, transcript_status=UNAVAILABLE, reason=found.blocked)
        elif stored is None:
            block.update(transcript=None, transcript_status=NOT_RUN)
        else:
            transcript = stored.block()
            size = len(json.dumps(transcript, ensure_ascii=False).encode("utf-8"))
            if size <= room:
                block["transcript"] = transcript
                room -= size
            else:
                block.update(transcript=None, transcript_status=OMITTED, reason="page_budget")
        found.blocks.append(block)
    return found


def _images_after(parsed: Any, transcribed: set[str] | frozenset[str] = frozenset()) -> set[str]:
    """Paragraphs directly followed by a graphic no transcript covers: a picture whose sha256
    is not in ``transcribed`` (stored transcripts shown), a drawn figure or a shape."""

    pictures: dict[str, int] = {}
    found: set[str] = set()
    for media in getattr(parsed, "media", None) or ():
        paragraph = media.after_paragraph_id
        if not paragraph:
            continue
        pictures[paragraph] = pictures.get(paragraph, 0) + len(media.images)
        if getattr(media, "figures", ()) or len(media.images) < media.count:
            found.add(paragraph)
    read: dict[str, int] = {}
    for anchor in getattr(parsed, "image_anchors", None) or ():
        if anchor.sha256 in transcribed:
            read[anchor.after_paragraph_id] = read.get(anchor.after_paragraph_id, 0) + 1
    found.update(paragraph for paragraph, count in pictures.items() if read.get(paragraph, 0) < count)
    return found


def _transcribed(parsed: Any, image_reads: Any | None) -> set[str]:
    """sha256 of the plan's pictures with a stored transcript, while transcripts are shown."""

    if _image_switch(image_reads) is not None:
        return set()
    return {
        anchor.sha256
        for anchor in unique_images(getattr(parsed, "image_anchors", None) or ())
        if anchor.status == ELIGIBLE and image_reads.transcript(anchor.sha256) is not None
    }


def _figure_counts(figures: list[Any]) -> dict[str, int]:
    return {"body": len(figures), "text_read": sum(1 for figure in figures if figure.kind == "shapes")}


def _page_figures(parsed: Any, page_rows: list[Any], *, opening: bool) -> list[dict[str, Any]]:
    """A block per drawn figure after ``page_rows`` (``opening``: and before the first
    paragraph): its text-box lines as written, or that its text was not read."""

    labels = _section_labels(parsed)
    page_ids = {item.paragraph_id for item in page_rows}
    blocks: list[dict[str, Any]] = []
    for figure in getattr(parsed, "figures", None) or ():
        if not (figure.after_paragraph_id in page_ids or (opening and not figure.after_paragraph_id)):
            continue
        block: dict[str, Any] = {
            "kind": "figure", "figure_id": figure.figure_id, "figure_kind": figure.kind,
            "section_path": figure.section_path,
        }
        if labels.get(figure.section_path):
            block["section"] = labels[figure.section_path]
        if figure.after_paragraph_id:
            block["paragraph_id"] = figure.after_paragraph_id
        if figure.kind == "shapes":
            block.update(label=FIGURE_TEXT_LABEL, texts=list(figure.texts[:FIGURE_PAGE_LINES]))
            if len(figure.texts) > FIGURE_PAGE_LINES:
                block["texts_clipped"] = True
        else:
            block.update(texts=[], text_status="not_read")
        block["drawing"] = "not_read"
        blocks.append(block)
    return blocks


def _figures_summary(blocks: list[dict[str, Any]]) -> str:
    shapes = sum(1 for block in blocks if block["figure_kind"] == "shapes")
    parts = []
    if shapes:
        parts.append(f"本页 {shapes} 处 Word 图形的文字已列出，图形未读")
    if len(blocks) > shapes:
        parts.append(f"{len(blocks) - shapes} 处图表或 SmartArt 的文字未读")
    return "；".join(parts) + "。" if parts else ""


def _image_anchors(parsed: Any) -> list[dict[str, Any]]:
    """Where the untranscribed pictures sit: section and the text just before each one.

    A picture with no text before it (cover art) has nothing to locate it by and is only counted.
    """

    paragraphs = {item.paragraph_id: item for item in parsed.paragraphs}
    labels: dict[str, str] = {}
    for section in parsed.sections:
        labels.setdefault(section.path, section.label or section.path)
    anchors: list[dict[str, Any]] = []
    seen: set[str] = set()
    for media in getattr(parsed, "media", None) or ():
        before = paragraphs.get(media.after_paragraph_id)
        if before is None or media.after_paragraph_id in seen:
            continue
        seen.add(media.after_paragraph_id)
        row: dict[str, Any] = {"section_path": media.section_path}
        if labels.get(media.section_path):
            row["section"] = labels[media.section_path]
        row["preceding_text"] = before.text[-IMAGE_CONTEXT_CHARS:]
        anchors.append(row)
    return anchors[:IMAGE_ANCHOR_LIMIT]


def _supersede_same_turn_annotation_draft(
    ann_dir: Path,
    *,
    context: Any,
    inbox_entry_id: str,
    stored_name: str,
) -> None:
    """Delete an obsolete earlier draft from the same turn+plan when the model revises its DOCX."""
    import json

    if context is None or not inbox_entry_id or not stored_name:
        return
    session_ref = str(getattr(context, "session_ref", "") or "").strip()
    turn_id = str(getattr(context, "turn_id", "") or "").strip()
    if not session_ref:
        return
    key = f"{session_ref}|{turn_id or 'turn-1'}|{inbox_entry_id}"
    ledger_path = ann_dir / ".turn-drafts.json"
    try:
        ann_dir.mkdir(parents=True, exist_ok=True)
        ledger: dict[str, str] = {}
        if ledger_path.is_file():
            loaded = json.loads(ledger_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                ledger = {str(k): str(v) for k, v in loaded.items() if isinstance(k, str) and isinstance(v, str)}
        previous = ledger.get(key)
        if previous and previous != stored_name:
            prev_path = (ann_dir / previous).resolve()
            if prev_path.parent == ann_dir.resolve() and prev_path.is_file():
                prev_path.unlink(missing_ok=True)
        ledger[key] = stored_name
        # Cap ledger size to the most recent 64 entries
        if len(ledger) > 64:
            for old_key in list(ledger.keys())[:-64]:
                ledger.pop(old_key, None)
        ledger_path.write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        return


def make_plan_annotation_executor(
    bound_index: Any | None,
    inbox: PlanInboxPort,
):
    """Create a native-comment copy from model-authored review findings."""

    del bound_index

    def execute_plan_annotation(
        parameters: Mapping[str, Any], context: Any,
    ) -> dict[str, Any]:
        from cdm_ir.plan.annotator import annotate_docx_copy, annotation_request

        inbox_entry_id = str(parameters.get("inbox_entry_id") or "").strip()
        raw_annotations = parameters.get("annotations")
        if not inbox_entry_id or not isinstance(raw_annotations, list) or not raw_annotations:
            return wrap_error(
                "plan.annotate_review",
                "invalid_args",
                "需要 inbox_entry_id 和非空 annotations。",
            )
        if len(raw_annotations) > 100 or any(
            not isinstance(item, Mapping) for item in raw_annotations
        ):
            return wrap_error(
                "plan.annotate_review",
                "invalid_args",
                "annotations 必须是最多100项的对象数组。",
            )
        document = inbox.get_document(inbox_entry_id)
        if document is None or document.suffix != ".docx":
            return wrap_error(
                "plan.annotate_review",
                "not_found",
                "只能标注已入库的 DOCX 方案。",
            )
        layout = getattr(inbox, "layout", None)
        artifact_root = getattr(layout, "artifacts", None)
        if artifact_root is None:
            return wrap_error(
                "plan.annotate_review",
                "precondition_missing",
                "当前项目没有可写的批注产物目录。",
            )
        normalized: list[dict[str, Any]] = []
        try:
            for raw in raw_annotations:
                normalized.append(
                    _resolve_annotation_request(
                        raw,
                        inbox_entry_id=inbox_entry_id,
                    )
                )
            requests = [annotation_request(item) for item in normalized]
        except (TypeError, ValueError) as error:
            return wrap_error(
                "plan.annotate_review",
                "invalid_args",
                str(error),
            )
        fingerprint = canonical_hash({
            "source_sha256": document.sha256,
            "annotations": normalized,
            "annotator": "builtin-ooxml-comments/2.1.0-cadh-author",
        })
        safe_stem = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff_-]+", "_", Path(document.original_name).stem)
        stored_name = f"{safe_stem}（模型审查批注版-{fingerprint[:8]}）.docx"
        output_path = Path(artifact_root) / "plan-annotations" / stored_name
        annotation_scope = _context_scope(context)
        project_ref = annotation_scope.project_ref if annotation_scope else ""
        artifact_ref = stable_id(
            "artifact.plan-annotation",
            project_ref,
            fingerprint,
        )
        project_id = (
            project_ref[len("project:"):]
            if project_ref.startswith("project:")
            else project_ref
        )
        artifact_relpath = f"plan-annotations/{stored_name}"
        download_url = (
            "/api/v1/projects/"
            f"{quote(project_id, safe='')}/artifacts/plan-annotations/"
            f"{quote(stored_name, safe='')}"
            if project_id
            else ""
        )
        reused = output_path.is_file()
        if reused:
            placements = []
            matched_count = len(requests)
            unmatched_count = 0
        else:
            artifact = annotate_docx_copy(document.data, output_path, requests)
            placements = [item.to_dict() for item in artifact.placements]
            matched_count = artifact.matched_count
            unmatched_count = artifact.unmatched_count
            if not matched_count:
                return wrap_error(
                    "plan.annotate_review",
                    "not_found",
                    "所有批注都无法定位到原始方案，未生成空批注副本。",
                    details={"placements": placements[:20]},
                )
        # If the model revised/retried annotation for the same plan within the same turn,
        # clean up the superseded intermediate draft so only the final version remains.
        _supersede_same_turn_annotation_draft(
            output_path.parent,
            context=context,
            inbox_entry_id=inbox_entry_id,
            stored_name=stored_name,
        )
        warnings = ["some_annotations_unmatched"] if unmatched_count else []
        refs = empty_refs()
        refs["artifacts"] = [artifact_ref]
        data = {
            "inbox_entry_id": inbox_entry_id,
            "artifact_ref": artifact_ref,
            "artifact_relpath": artifact_relpath,
            "download_url": download_url,
            "stored_name": stored_name,
            "annotation_count": matched_count,
            "unmatched_count": unmatched_count,
            "reused": reused,
            "annotation_backend": "builtin_ooxml",
            "comment_author": "CADH",
            "items": placements[:20],
        }
        return wrap_ok(
            "plan.annotate_review",
            f"已生成方案批注副本：成功定位 {matched_count} 条，未定位 {unmatched_count} 条。",
            data,
            counts=empty_counts(
                total=len(requests), returned=min(len(placements), 20),
                truncated=len(placements) > 20,
            ),
            refs=refs,
            warnings=warnings,
        )

    execute_plan_annotation.capability_id = "plan.annotate_review"
    execute_plan_annotation.enabled = True
    execute_plan_annotation.read_only = False
    execute_plan_annotation.deterministic = True
    return execute_plan_annotation


def _resolve_annotation_request(
    raw: Mapping[str, Any],
    *,
    inbox_entry_id: str,
) -> dict[str, Any]:
    del inbox_entry_id
    payload = dict(raw)
    allowed = {
        "finding_id", "anchor_text", "anchor", "comment", "severity", "category",
    }
    unknown = sorted(set(payload) - allowed)
    if unknown:
        raise ValueError(f"批注包含未知字段：{', '.join(unknown)}")
    anchor_text = str(payload.get("anchor_text") or "").strip()
    anchor = str(payload.get("anchor") or "").strip()
    if not anchor_text and not anchor:
        raise ValueError("每条批注都需要 plan_fact_ref、anchor_text 或 anchor。")
    comment = str(payload.get("comment") or "").strip()
    if not comment or len(comment) > 4000:
        raise ValueError("comment 必须为1～4000字符。")
    payload["anchor_text"] = anchor_text
    if anchor:
        payload["anchor_path"] = anchor
    payload.pop("anchor", None)
    return payload


def make_plan_intake_executor(inbox: PlanInboxPort):
    def execute_plan_intake(parameters: Mapping[str, Any], context: Any) -> dict[str, Any]:
        writer = getattr(context, "writer", None)
        if writer is None:
            raise RuntimeError("Ground writer is absent for plan.intake")
        scope = _context_scope(context)
        wanted = str(parameters.get("inbox_entry_id") or "").strip()
        if wanted and not wanted.startswith("inbox:"):
            wanted = ""
        documents = inbox.list_documents()
        if wanted:
            documents = [item for item in documents if item.entry_id == wanted]
            if not documents:
                return {
                    "emitted_fact_refs": [],
                    "warnings": ["unknown_inbox_entry"],
                    "count": 0,
                    "labels": [],
                }
        emitted: list[str] = []
        warnings: list[str] = []
        labels: list[str] = []
        written = reused = 0
        for document in documents:
            refs, reused_count, doc_warnings = _intake_one(document, writer, context, scope)
            emitted.extend(refs)
            reused += reused_count
            written += max(0, len(refs) - reused_count)
            warnings.extend(doc_warnings)
            labels.append(document.title)
        unique_warnings = list(dict.fromkeys(warnings))
        data = {
            "count": len(emitted),
            "labels": labels,
            "written_count": written,
            "reused_count": reused,
        }
        if not emitted:
            return wrap_empty(
                INTAKE_ID,
                "施工方案：inbox 没有可入库文档。",
                data,
                warnings=unique_warnings,
            )
        return wrap_ok(
            INTAKE_ID,
            f"施工方案已入库 {len(labels)} 份，写入 {written} 条、复用 {reused} 条。",
            data,
            counts=empty_counts(total=len(emitted), returned=0, truncated=False),
            warnings=unique_warnings,
        )

    execute_plan_intake.capability_id = INTAKE_ID
    execute_plan_intake.enabled = True
    return execute_plan_intake


def make_plan_list_executor(bound_index: Any | None = None):
    def execute_plan_list(parameters: Mapping[str, Any], context: Any) -> dict[str, Any]:
        index = _resolve_index(context, bound_index)
        if index is None:
            return wrap_error(
                "plan.list", "precondition_missing", "Ground 索引不存在，请先建立索引。",
            )
        try:
            requested_limit = max(1, int(parameters.get("limit") or CARD_LIMIT))
        except (TypeError, ValueError):
            return wrap_error("plan.list", "invalid_args", "limit 必须是正整数。")
        limit = min(requested_limit, CARD_LIMIT)
        scope = _context_scope(context)
        try:
            docs = _latest_facts(index, "plan_doc", scope)
            params = _latest_facts(index, "plan_param", scope)
        except IncompletePlanIndexError as error:
            return _incomplete_index_error("plan.list", error)
        param_count = len(params)
        cards = [_doc_card(item) for item in docs]
        total = len(cards)
        truncated = total > limit
        shown = cards[:limit]
        warnings = limit_warnings(
            requested_limit, CARD_LIMIT, paged=False,
            more="还有方案未列出，全部文档用 ui.catalog.documents 查看。" if truncated else "",
        )
        data = {
            "documents": shown,
            "items": shown,
            "counts": {"documents": total, "params": param_count},
        }
        refs = empty_refs()
        refs["facts"] = [str(item.get("fact_ref")) for item in shown if item.get("fact_ref")]
        if not shown:
            return wrap_empty(
                "plan.list",
                "施工方案侧：项目内还没有方案文档。",
                data,
                refs=refs,
                warnings=warnings,
            )
        summary = f"施工方案侧：项目内 {total} 份方案，共 {param_count} 条参数。不得当图纸事实引用。"
        if truncated:
            return wrap_truncated(
                "plan.list",
                f"施工方案侧：项目内 {total} 份方案，只列出前 {len(shown)} 份，"
                f"共 {param_count} 条参数。不得当图纸事实引用。",
                data,
                counts=empty_counts(total=total, returned=len(shown), truncated=True),
                refs=refs,
                warnings=warnings,
            )
        return wrap_ok(
            "plan.list", summary, data,
            counts=empty_counts(total=total, returned=len(shown), truncated=False),
            refs=refs,
            warnings=warnings,
        )

    execute_plan_list.capability_id = "plan.list"
    execute_plan_list.enabled = True
    return execute_plan_list


def make_plan_sections_executor(bound_index: Any | None = None):
    def execute_plan_sections(parameters: Mapping[str, Any], context: Any) -> dict[str, Any]:
        inbox_entry_id = str(parameters.get("inbox_entry_id") or "").strip()
        if not inbox_entry_id:
            return wrap_error(
                "plan.sections", "invalid_args", "缺少 inbox_entry_id。",
                details={"field": "inbox_entry_id"},
            )
        index = _resolve_index(context, bound_index)
        if index is None:
            return wrap_error(
                "plan.sections", "precondition_missing", "Ground 索引不存在，请先建立索引。",
            )
        scope = _context_scope(context)
        try:
            docs = [
                item for item in _latest_facts(index, "plan_doc", scope)
                if str(_value(item).get("inbox_entry_id") or "") == inbox_entry_id
            ]
        except IncompletePlanIndexError as error:
            return _incomplete_index_error("plan.sections", error)
        if not docs:
            return wrap_error(
                "plan.sections", "not_found",
                f"未知 inbox_entry_id：{inbox_entry_id}。",
                recovery_hint="先 plan.list 拿真实 inbox_entry_id。",
                details={"inbox_entry_id": inbox_entry_id},
            )
        try:
            sections = [
                item for item in _latest_facts(index, "plan_section", scope)
                if str(_value(item).get("inbox_entry_id") or "") == inbox_entry_id
            ]
            params = [
                item for item in _latest_facts(index, "plan_param", scope)
                if str(_value(item).get("inbox_entry_id") or "") == inbox_entry_id
            ]
        except IncompletePlanIndexError as error:
            return _incomplete_index_error("plan.sections", error)
        count_by_path: dict[str, int] = {}
        for item in params:
            path = str(_value(item).get("section_path") or "")
            count_by_path[path] = count_by_path.get(path, 0) + 1
        cards = [_section_card(item, count_by_path) for item in sections]
        cards.sort(key=lambda item: _path_sort_key(str(item.get("path") or "")))
        truncated = len(cards) > CARD_LIMIT
        shown = cards[:CARD_LIMIT]
        data = {"sections": shown, "items": shown}
        refs = empty_refs()
        refs["facts"] = [str(item.get("fact_ref")) for item in shown if item.get("fact_ref")]
        warnings = (
            [] if _value(docs[0]).get("parse_version") == PLAN_PARSE_VERSION
            else [STALE_PARSE_WARNING]
        )
        if not shown:
            return wrap_empty(
                "plan.sections", "施工方案侧：该方案没有章节。", data, refs=refs, warnings=warnings,
            )
        summary = f"施工方案侧：方案目录 {len(cards)} 节。"
        if truncated:
            return wrap_truncated(
                "plan.sections",
                f"施工方案侧：方案目录 {len(cards)} 节，只列出前 {len(shown)} 节；"
                "其余章节见 plan.read 各页的 data.sections。",
                data,
                counts=empty_counts(total=len(cards), returned=len(shown), truncated=True),
                refs=refs,
                warnings=warnings,
            )
        return wrap_ok(
            "plan.sections", summary, data,
            counts=empty_counts(total=len(shown), returned=len(shown), truncated=False),
            refs=refs,
            warnings=warnings,
        )

    execute_plan_sections.capability_id = "plan.sections"
    execute_plan_sections.enabled = True
    return execute_plan_sections


def make_plan_search_executor(
    bound_index: Any | None = None,
    *,
    plan_inbox: PlanInboxPort | None = None,
    image_reads: Any | None = None,
):
    """Extracted plan_param facts (match=param), then the plan text plan.read serves (match=body),
    then, while plan.image_transcribe is on, the stored transcripts of the plan's pictures
    (match=image_transcript, labelled 图片转写·待核对)."""

    def execute_plan_search(parameters: Mapping[str, Any], context: Any) -> dict[str, Any]:
        text = str(parameters.get("text") or "").strip()
        member_id = "".join(unicodedata.normalize("NFKC", str(parameters.get("member_id") or "")).split())
        if not text and not member_id:
            return wrap_error(
                "plan.search", "invalid_args",
                "至少提供 text 或 member_id。",
                details={"fields": ["text", "member_id"]},
            )
        index = _resolve_index(context, bound_index)
        if index is None:
            return wrap_error(
                "plan.search", "precondition_missing", "Ground 索引不存在，请先建立索引。",
            )
        try:
            requested_limit = max(1, int(parameters.get("limit") or CARD_LIMIT))
        except (TypeError, ValueError):
            return wrap_error("plan.search", "invalid_args", "limit 必须是正整数。")
        limit = min(requested_limit, CARD_LIMIT)
        param_type = canonicalize_param_type(str(parameters.get("param_type") or ""))
        if param_type and param_type not in PARAM_TYPES:
            return wrap_error(
                "plan.search",
                "invalid_args",
                "param_type 必须是闭集之一：" + " / ".join(PARAM_TYPES) + "。",
                details={"fields": ["param_type"], "closed_set": list(PARAM_TYPES)},
            )
        inbox_entry_id = str(parameters.get("inbox_entry_id") or "").strip()
        scope = _context_scope(context)
        from cdm_ir.plan.normalize import normalize_member_id

        member_norm = ""
        if member_id:
            parsed = normalize_member_id(member_id)
            member_norm = parsed["member_id_norm"] if parsed else member_id.upper()
        hits = []
        try:
            facts = _latest_facts(index, "plan_param", scope)
            docs = _latest_facts(index, "plan_doc", scope)
        except IncompletePlanIndexError as error:
            return _incomplete_index_error("plan.search", error)
        for item in facts:
            value = _value(item)
            if inbox_entry_id and str(value.get("inbox_entry_id") or "") != inbox_entry_id:
                continue
            if param_type and str(value.get("param_type") or "") != param_type:
                continue
            if member_norm:
                by_member = str(value.get("member_id_norm") or "") == member_norm
                by_text = bool(text) and text.casefold() in str(value.get("quote") or "").casefold()
                if not (by_member or by_text):
                    continue
            else:
                blob = " ".join(
                    str(value.get(key) or "")
                    for key in ("quote", "member_id_norm", "member_raw", "value_raw", "param_type")
                )
                if text.casefold() not in blob.casefold():
                    continue
                by_member, by_text = False, True
            card = _hit_card(item)
            if member_norm and text:
                card["matched_by"] = _matched_by(by_member, by_text)
            hits.append(card)
        known = [
            entry
            for entry in dict.fromkeys(
                str(_value(item).get("inbox_entry_id") or "") for item in (*docs, *facts)
            )
            if entry
        ]
        body = _search_plan_body(
            plan_inbox,
            [inbox_entry_id] if inbox_entry_id else known,
            text=text,
            member_id=member_id,
            member_norm=member_norm,
            image_reads=image_reads,
        )
        if inbox_entry_id and inbox_entry_id not in known and not body.searched:
            return wrap_error(
                "plan.search", "not_found", f"未知 inbox_entry_id：{inbox_entry_id}。",
                recovery_hint="先用 plan.list 取方案的 inbox_entry_id，原样传入。",
                details={"fields": ["inbox_entry_id"]},
            )
        cited = {
            (card.get("inbox_entry_id"), card.get("paragraph_id"))
            for card in hits
            if card.get("paragraph_id")
        }
        body_hits = [
            card for card in body.hits
            if (card["inbox_entry_id"], card["paragraph_id"]) not in cited
        ]
        return _search_envelope(
            member_norm,
            text,
            hits,
            body_hits,
            body,
            limit=limit,
            requested_limit=requested_limit,
        )

    execute_plan_search.capability_id = "plan.search"
    execute_plan_search.enabled = True
    return execute_plan_search


@dataclass
class _BodySearch:
    """What the plan-text half of plan.search read and found."""

    hits: list[dict[str, Any]] = field(default_factory=list)
    searched: list[str] = field(default_factory=list)
    unsearched: list[str] = field(default_factory=list)
    incomplete: list[str] = field(default_factory=list)
    paragraphs: int = 0
    media_count: int = 0
    # Some picture sits before the first heading (cover / title page).
    cover_media: bool = False
    images: list[dict[str, Any]] = field(default_factory=list)
    all_terms: bool = False
    image_hits: list[dict[str, Any]] = field(default_factory=list)
    # The searched plans' distinct pictures by status, and how many have a transcript;
    # None while transcripts are not shown (task off, assist not wired).
    image_counts: dict[str, int] | None = None
    # (inbox_entry_id, image_id) of pictures the task may read that have no transcript yet.
    untranscribed: list[tuple[str, str]] = field(default_factory=list)
    # Why plan.read_images can have nothing transcribed now (e.g. real_llm_disabled).
    transcription_blocked: str | None = None
    # Drawn figures holding text (cdm_ir.plan.chapter_tree.PlanFigure), and those whose
    # text-box lines were searched ("shapes"); the others' text is not read.
    figures: int = 0
    figure_texts: int = 0
    figure_hits: list[dict[str, Any]] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        return bool(self.searched) and not self.unsearched and not self.incomplete

    def embedded_images(self) -> str:
        counts = self.image_counts
        if counts:
            transcribed = counts["transcribed"]
            if transcribed and not self.untranscribed and not counts[UNSUPPORTED_FORMAT] and not self.figures:
                return "transcribed_by_model"
            if transcribed:
                return "partially_transcribed"
        return "not_transcribed"

    def figures_unread(self) -> str:
        """What of the drawn figures no search covered, as a clause ("" without figures)."""

        parts = []
        if self.figure_texts:
            parts.append(f"{self.figure_texts} 处 Word 图形只读了其中的文字，图形未读")
        if self.figures > self.figure_texts:
            parts.append(f"{self.figures - self.figure_texts} 处图表或 SmartArt 的文字未读")
        return "；".join(parts)

    def unread_images(self) -> int:
        """Pictures that may hold text no transcript covers: no transcript yet or a format the model does not take."""

        counts = self.image_counts or {}
        return len(self.untranscribed) + counts.get(UNSUPPORTED_FORMAT, 0)

    def coverage(self) -> dict[str, Any]:
        if self.searched:
            row: dict[str, Any] = {
                "body_text": "searched" if self.complete else "partial",
                "documents": len(self.searched),
                "paragraphs": self.paragraphs,
            }
        else:
            row = {"body_text": "not_searched"}
        if self.unsearched:
            row["unsearched_entries"] = self.unsearched[:UNSEARCHED_LIST_LIMIT]
            row["unsearched_count"] = len(self.unsearched)
        if self.incomplete:
            row["incomplete_entries"] = self.incomplete[:UNSEARCHED_LIST_LIMIT]
        if self.figures:
            row["figure_counts"] = {"body": self.figures, "text_read": self.figure_texts}
        if self.media_count or self.figures:
            row["embedded_media_count"] = self.media_count
            row["embedded_images"] = self.embedded_images()
            if self.image_counts is not None:
                row["image_transcripts"] = {
                    "searched": self.image_counts["transcribed"],
                    "untranscribed": len(self.untranscribed),
                    "unsupported_format": self.image_counts[UNSUPPORTED_FORMAT],
                    "label": TRANSCRIPT_LABEL,
                }
            if self.images:
                row["images"] = self.images
        return row


def _search_plan_body(
    inbox: PlanInboxPort | None,
    entries: list[str],
    *,
    text: str,
    member_id: str,
    member_norm: str,
    image_reads: Any | None = None,
) -> _BodySearch:
    """Every paragraph of the plans plan.read serves that mentions the member mark or the text,
    then every row and line of their pictures' stored transcripts that does (while shown).

    The text matches as one string first; only when no paragraph holds it do its words, split
    at spaces or , 、 ; : /, have to share a paragraph (all_terms); transcripts likewise.
    """

    found = _BodySearch()
    documents: list[tuple[str, Any]] = []
    for entry in entries:
        try:
            document = inbox.get_document(entry) if inbox is not None else None
            parsed = parse_inbox_document_cached(document) if document is not None else None
        except Exception:
            logger.warning("plan.search could not read the plan text of %s", entry, exc_info=True)
            document, parsed = None, None
        if document is None or parsed is None:
            found.unsearched.append(entry)
            continue
        found.searched.append(entry)
        if parsed.parse_status != "ok":
            found.incomplete.append(entry)
        found.paragraphs += len(parsed.paragraphs)
        found.media_count += _embedded_media_count(document)
        found.cover_media = found.cover_media or any(
            not media.section_path for media in getattr(parsed, "media", None) or ()
        )
        documents.append((entry, parsed))
    if len(documents) == 1:
        found.images = _image_anchors(documents[0][1])
    rows = []
    for entry, parsed in documents:
        pictured = _images_after(parsed, _transcribed(parsed, image_reads))
        for paragraph, body, label in _body_rows(parsed):
            rows.append((entry, paragraph, body, label, paragraph.paragraph_id in pictured))
    by_member, by_text, found.all_terms = _match_texts(
        [row[2] for row in rows], text=text, member_id=member_id, member_norm=member_norm,
    )
    for at in sorted(by_member.keys() | by_text.keys()):
        entry, paragraph, body, label, picture = rows[at]
        card = _body_card(entry, paragraph, body, label, [*by_member.get(at, ()), *by_text.get(at, ())], picture)
        if member_id and text:
            card["matched_by"] = _matched_by(at in by_member, at in by_text)
        found.hits.append(card)
    _search_figures(found, documents, text=text, member_id=member_id, member_norm=member_norm)
    if documents and _image_switch(image_reads) is None:
        _search_transcripts(found, documents, image_reads, text=text, member_id=member_id, member_norm=member_norm)
    return found


Matches = dict[int, list[tuple[str, tuple[int, int]]]]


def _match_texts(
    texts: list[str], *, text: str, member_id: str, member_norm: str,
) -> tuple[Matches, Matches, bool]:
    """(by_member, by_text, all_terms): which of ``texts`` mention the member mark, which the text,
    each with the matched word and its span; all_terms when the text matched word by word."""

    folded = [_folded(body) for body in texts]
    pattern = _member_pattern(member_norm) if member_norm else None
    member_needle = _folded(member_id)[0] if member_id and pattern is None else ""
    needle = _folded(normalize_plan_text(text))[0] if text else ""
    by_member: Matches = {}
    by_text: Matches = {}
    for at, (body, (letters, origins)) in enumerate(zip(texts, folded)):
        span = _member_span(pattern, body) or _find_folded(letters, origins, member_needle)
        if span is not None:
            by_member[at] = [(member_norm, span)]
        span = _find_folded(letters, origins, needle)
        if span is not None:
            by_text[at] = [(text, span)]
    all_terms = False
    terms = _query_terms(text) if text and not by_text else {}
    if len(terms) >= 2:
        for at, (letters, origins) in enumerate(folded):
            spans = [(word, _find_folded(letters, origins, key)) for key, word in terms.items()]
            if all(span is not None for _word, span in spans):
                by_text[at] = spans
        all_terms = bool(by_text)
    return by_member, by_text, all_terms


def _search_transcripts(
    found: _BodySearch,
    documents: list[tuple[str, Any]],
    image_reads: Any,
    *,
    text: str,
    member_id: str,
    member_norm: str,
) -> None:
    """Rows (cells joined by " | ") and lines of the stored transcripts that match, as
    match=image_transcript cards; counts what was and was not searched."""

    counts = {ELIGIBLE: 0, SKIPPED_DECORATIVE: 0, UNSUPPORTED_FORMAT: 0, "transcribed": 0}
    found.transcription_blocked = image_reads.transcription_blocked()
    units: list[tuple[str, Any, str, Any, str, bool, str]] = []
    for entry, parsed in documents:
        labels = _section_labels(parsed)
        for anchor in unique_images(getattr(parsed, "image_anchors", None) or ()):
            counts[anchor.status] = counts.get(anchor.status, 0) + 1
            if anchor.status != ELIGIBLE:
                continue
            stored = image_reads.transcript(anchor.sha256)
            if stored is None:
                found.untranscribed.append((entry, anchor.image_id))
                continue
            counts["transcribed"] += 1
            label = labels.get(anchor.section_path, "")
            unsure = set(stored.uncertain)
            for row_number, row in enumerate(stored.rows, start=1):
                if any(row):
                    places = {f"r{row_number}c{column}" for column in range(1, len(row) + 1)}
                    units.append((entry, anchor, label, stored, f"r{row_number}", bool(places & unsure), " | ".join(row)))
            for line_number, line in enumerate(stored.free_text, start=1):
                if line:
                    place = f"t{line_number}"
                    units.append((entry, anchor, label, stored, place, place in unsure, line))
    found.image_counts = counts
    by_member, by_text, _all_terms = _match_texts(
        [unit[-1] for unit in units], text=text, member_id=member_id, member_norm=member_norm,
    )
    for at in sorted(by_member.keys() | by_text.keys()):
        card = _transcript_card(*units[at], [*by_member.get(at, ()), *by_text.get(at, ())])
        if member_id and text:
            card["matched_by"] = _matched_by(at in by_member, at in by_text)
        found.image_hits.append(card)


def _search_figures(
    found: _BodySearch,
    documents: list[tuple[str, Any]],
    *,
    text: str,
    member_id: str,
    member_norm: str,
) -> None:
    """The text-box lines of the plans' drawn figures that match, as match=figure_text cards
    (one per distinct line of a figure); counts the figures."""

    units: list[tuple[str, Any, str, int, str]] = []
    for entry, parsed in documents:
        labels = _section_labels(parsed)
        for figure in getattr(parsed, "figures", None) or ():
            found.figures += 1
            if figure.kind != "shapes":
                continue
            found.figure_texts += 1
            for number, line in enumerate(figure.texts, start=1):
                units.append((entry, figure, labels.get(figure.section_path, ""), number, line))
    if not units:
        return
    by_member, by_text, _all_terms = _match_texts(
        [unit[-1] for unit in units], text=text, member_id=member_id, member_norm=member_norm,
    )
    seen: set[tuple[str, str, str]] = set()
    for at in sorted(by_member.keys() | by_text.keys()):
        entry, figure, label, number, line = units[at]
        if (entry, figure.figure_id, line) in seen:
            continue
        seen.add((entry, figure.figure_id, line))
        matched = [*by_member.get(at, ()), *by_text.get(at, ())]
        start = min(span[0] for _word, span in matched)
        end = max(span[1] for _word, span in matched)
        if end - start > BODY_QUOTE_LIMIT:
            start, end = matched[0][1]
        left, right = _quote_window(line, start, end)
        card: dict[str, Any] = {
            "match": "figure_text",
            "source": "figure_text",
            "label": FIGURE_TEXT_LABEL,
            "section_path": figure.section_path,
        }
        if label:
            card["section"] = label
        card["quote"] = line[left:right].strip()
        if len(line) > BODY_QUOTE_LIMIT:
            card["quote_clipped"] = True
        card.update(place=f"t{number}", figure_id=figure.figure_id)
        if figure.after_paragraph_id:
            card["after_paragraph_id"] = figure.after_paragraph_id
        card["inbox_entry_id"] = entry
        if member_id and text:
            card["matched_by"] = _matched_by(at in by_member, at in by_text)
        found.figure_hits.append(card)


def _transcript_card(
    entry: str,
    anchor: Any,
    label: str,
    stored: Any,
    place: str,
    uncertain: bool,
    body: str,
    matched: list[tuple[str, tuple[int, int]]],
) -> dict[str, Any]:
    """One transcript row or line hit; never a plan quote: the label says it is a model reading."""

    start = min(span[0] for _word, span in matched)
    end = max(span[1] for _word, span in matched)
    if end - start > BODY_QUOTE_LIMIT:
        start, end = matched[0][1]
    left, right = _quote_window(body, start, end)
    card: dict[str, Any] = {
        "match": "image_transcript",
        "source": "image_transcript",
        "label": TRANSCRIPT_LABEL,
        "section_path": anchor.section_path,
    }
    if label:
        card["section"] = label
    card["quote"] = body[left:right].strip()
    if len(body) > BODY_QUOTE_LIMIT:
        card["quote_clipped"] = True
    card["place"] = place
    if place.startswith("r") and place != "r1" and stored.rows and any(stored.rows[0]):
        card["header"] = " | ".join(stored.rows[0])[:TRANSCRIPT_HEADER_CHARS]
    if uncertain:
        card["uncertain"] = True
    card["image_id"] = anchor.image_id
    if anchor.after_paragraph_id:
        card["after_paragraph_id"] = anchor.after_paragraph_id
    card.update({"inbox_entry_id": entry, "proposal_ref": stored.record_id})
    return card


def _query_terms(text: str) -> dict[str, str]:
    """The query's words (folded form → word as typed, after normalize_plan_text), each once."""

    terms: dict[str, str] = {}
    for word in _TERM_BREAKS.split(normalize_plan_text(text)):
        key = _folded(word)[0]
        if key:
            terms.setdefault(key, word)
    return terms


def _matched_by(member: bool, text: bool) -> list[str]:
    return [name for name, hit in (("member_id", member), ("text", text)) if hit]


def _body_rows(parsed: Any) -> Iterator[tuple[Any, str, str]]:
    """(paragraph, its full text, section label) in reading order."""

    text = str(parsed.normalized_text or "")
    for paragraph in parsed.paragraphs:
        start, end = int(paragraph.char_start), int(paragraph.char_end)
        body = text[start:end] if 0 <= start < end <= len(text) else ""
        if len(body) < len(paragraph.text):
            body = paragraph.text
        yield paragraph, body, str(paragraph.section_label or paragraph.section_path or "")


def _folded(text: str) -> tuple[str, list[int]]:
    """``text`` case-folded with whitespace removed, and the index each character came from."""

    chars: list[str] = []
    origins: list[int] = []
    for index, char in enumerate(text):
        if char.isspace():
            continue
        folded = char.casefold()
        chars.append(folded)
        origins.extend([index] * len(folded))
    return "".join(chars), origins


def _find_folded(folded: str, origins: list[int], needle: str) -> tuple[int, int] | None:
    at = folded.find(needle) if needle else -1
    if at < 0:
        return None
    return origins[at], origins[at + len(needle) - 1] + 1


def _member_pattern(member_norm: str) -> re.Pattern[str] | None:
    """KZ1 as written in running text (KZ1, KZ-1, KZ01), never inside KZ10 or WKZ1."""

    shape = _MEMBER_SHAPE.fullmatch(member_norm)
    if shape is None:
        return None
    letters, number, suffix = shape.groups()
    return re.compile(
        rf"(?<![A-Za-z0-9]){letters}[-_\s]*0*{number}{suffix}(?![A-Za-z0-9])",
        re.IGNORECASE,
    )


def _member_span(pattern: re.Pattern[str] | None, body: str) -> tuple[int, int] | None:
    hit = pattern.search(body) if pattern is not None else None
    return hit.span() if hit else None


def _quote_window(body: str, start: int, end: int) -> tuple[int, int]:
    """Bounds of the verbatim slice of ``body`` quoted for [start, end), from its sentence start where it fits."""

    if len(body) <= BODY_QUOTE_LIMIT:
        return 0, len(body)
    if end - start >= BODY_QUOTE_LIMIT:
        return start, start + BODY_QUOTE_LIMIT
    left = max(body.rfind(mark, 0, start) for mark in _SENTENCE_BREAKS) + 1
    if end - left > BODY_QUOTE_LIMIT:
        left = max(0, start - (BODY_QUOTE_LIMIT - (end - start)) // 3)
    right = min(len(body), left + BODY_QUOTE_LIMIT)
    return max(0, right - BODY_QUOTE_LIMIT), right


def _body_card(
    entry: str,
    paragraph: Any,
    body: str,
    label: str,
    matched: list[tuple[str, tuple[int, int]]],
    picture: bool,
) -> dict[str, Any]:
    """One paragraph hit. ``matched`` pairs each matched word with its span, the member mark first.

    The quote holds them all when they fit in one window, else the first; words left out are
    listed in outside_quote.
    """

    start = min(span[0] for _word, span in matched)
    end = max(span[1] for _word, span in matched)
    if end - start > BODY_QUOTE_LIMIT:
        start, end = matched[0][1]
    left, right = _quote_window(body, start, end)
    card: dict[str, Any] = {"match": "body", "section_path": paragraph.section_path}
    if label:
        card["section"] = label
    card["quote"] = body[left:right].strip()
    if len(body) > BODY_QUOTE_LIMIT:
        card["quote_clipped"] = True
    outside = [
        word for word, (begin, finish) in matched
        if begin < left or min(finish, begin + BODY_QUOTE_LIMIT) > right
    ]
    if outside:
        card["outside_quote"] = list(dict.fromkeys(outside))
    if picture:
        card["images_after"] = True
    card.update({
        "paragraph_id": paragraph.paragraph_id,
        "inbox_entry_id": entry,
        "source": paragraph.source,
    })
    return card


def _search_envelope(
    member: str,
    text: str,
    params: list[dict[str, Any]],
    body_hits: list[dict[str, Any]],
    body: _BodySearch,
    *,
    limit: int,
    requested_limit: int,
) -> dict[str, Any]:
    """The plan.search envelope, holding back trailing hits until it renders within INLINE_BUDGET."""

    found = [*params, *body_hits, *body.figure_hits, *body.image_hits]
    total = len(found)
    coverage = body.coverage()
    match_counts = {"param": len(params), "body": len(body_hits)}
    if body.figures:
        match_counts["figure_text"] = len(body.figure_hits)
    if body.image_counts is not None:
        match_counts["image_transcript"] = len(body.image_hits)

    def build(count: int) -> dict[str, Any]:
        shown = found[:count]
        truncated = total > len(shown)
        data: dict[str, Any] = {
            "hits": shown,
            "items": shown,
            "match_counts": dict(match_counts),
            "reading_coverage": coverage,
        }
        if body.all_terms:
            data["body_match"] = "all_terms"
        refs = empty_refs()
        refs["facts"] = [str(card["fact_ref"]) for card in shown if card.get("fact_ref")]
        warnings = limit_warnings(
            requested_limit, CARD_LIMIT, paged=False,
            more="还有命中未返回，请换更具体的词或加 inbox_entry_id 缩小范围。" if truncated else "",
        )
        summary = _search_summary(member, text, found, len(params), shown, body)
        if not shown:
            return wrap_empty(
                "plan.search", summary, data, refs=refs, warnings=warnings,
                next_hints=_empty_search_hints(body),
            )
        hints = None
        if body_hits:
            hints = list(_BODY_HIT_HINTS)
            if params:
                hints.append({"tool": "plan.cross_check", "why": "对命中参数做对账"})
        pictures = [card for card in shown if card.get("match") == "image_transcript"]
        if pictures:
            entry = str(pictures[0]["inbox_entry_id"])
            ids = list(dict.fromkeys(card["image_id"] for card in pictures if card["inbox_entry_id"] == entry))
            hints = [*(hints or ()), {
                "tool": READ_IMAGES_ID,
                "why": f"读命中图片的整张转写（{TRANSCRIPT_LABEL}），引用时写图片位置（章节、第几张图），不写 img: 编号",
                "args": {"inbox_entry_id": entry, "image_ids": ids[:MAX_IMAGE_IDS]},
            }]
        counts = empty_counts(total=total, returned=len(shown), truncated=truncated)
        wrap = wrap_truncated if truncated else wrap_ok
        return wrap(
            "plan.search", summary, data,
            counts=counts, refs=refs, warnings=warnings, next_hints=hints,
        )

    count = min(limit, total)
    envelope = build(count)
    while count > 1 and host_rendered_bytes(envelope) > INLINE_BUDGET:
        count -= 1
        envelope = build(count)
    return envelope


def _empty_search_hints(body: _BodySearch) -> list[dict[str, str]] | None:
    """Next steps for an empty plan.search; None keeps the catalogue default."""

    if body.complete:
        if not body.media_count and not body.figures:
            return None
        if body.image_counts is not None:
            return _transcript_search_hints(body)
        where = "读 reading_coverage.images 所列位置前后的原文" if body.images else "逐段读方案原文"
        return [
            {"tool": "plan.read", "why": f"{where}；图片内容未核对，答“{PICTURES_UNCHECKED_ANSWER}”"},
            {"tool": "plan.search", "why": "可换更短的同义词再搜一次"},
        ]
    if body.searched or body.unsearched:
        return list(_UNSEARCHED_HINTS)
    return None


def _transcript_search_hints(body: _BodySearch) -> list[dict[str, Any]]:
    """Next steps when neither the text nor the stored transcripts hold the query."""

    if body.untranscribed and body.transcription_blocked is None:
        entry = body.untranscribed[0][0]
        ids = [image_id for owner, image_id in body.untranscribed if owner == entry]
        return [
            {
                "tool": READ_IMAGES_ID,
                "why": f"转写尚未转写的图片后再搜（结果为{TRANSCRIPT_LABEL}）",
                "args": {"inbox_entry_id": entry, "image_ids": ids[:MAX_IMAGE_IDS]},
            },
            {"tool": "plan.search", "why": "可换更短的同义词再搜一次"},
        ]
    return [{"tool": "plan.search", "why": "可换更短的同义词再搜一次"}]


def _search_summary(
    member: str,
    text: str,
    found: list[dict[str, Any]],
    params: int,
    shown: list[dict[str, Any]],
    body: _BodySearch,
) -> str:
    """Says "方案中没有" only after both the extracted params and the whole plan text were searched.

    With both a member mark and a text, each is counted on its own: a text hit is never
    reported as a hit for the member.
    """

    quoted = "或".join(f"「{_summary_label(label)}」" for label in (member, text) if label)
    if found:
        pictures = len(body.image_hits)
        drawn = len(body.figure_hits)
        body_hits = len(found) - params - pictures - drawn
        if member and text:
            by_member = sum("member_id" in card.get("matched_by", ()) for card in found)
            by_text = sum("text" in card.get("matched_by", ()) for card in found)
            member_part = f"命中 {by_member} 条" if by_member else "未命中"
            text_part = (f"各词同段命中 {by_text} 条" if body.all_terms else f"命中 {by_text} 条") if by_text else "未命中"
            head = f"构件号「{_summary_label(member)}」{member_part}，原文「{_summary_label(text)}」{text_part}；"
            if params and body_hits:
                kinds = f"抽出参数 {params} 条、正文 {body_hits} 段（match=body）"
            elif params:
                kinds = f"抽出参数 {params} 条"
            elif body_hits:
                kinds = f"正文 {body_hits} 段（match=body 原文，非抽出参数）"
            else:
                kinds = ""
        else:
            head = quoted
            if params and body_hits:
                kinds = f"命中 {params} 条抽出参数、{body_hits} 段正文（match=body）"
            elif params:
                kinds = f"命中 {params} 条抽出参数"
            elif body_hits and body.all_terms:
                kinds = f"整句未命中，各词同段出现的正文 {body_hits} 段（match=body 原文，非抽出参数）"
            elif body_hits:
                kinds = f"正文命中 {body_hits} 段（match=body 原文，非抽出参数）"
            else:
                kinds = ""
        extra = []
        if drawn:
            extra.append(f"{FIGURE_TEXT_LABEL} {drawn} 条（方案原文，图形未读）")
        if pictures:
            unsure = sum(1 for card in body.image_hits if card.get("uncertain"))
            doubt = f"，其中 {unsure} 条看不清" if unsure else ""
            extra.append(f"图片转写 {pictures} 条（待核对，非方案原文{doubt}）")
        if extra and kinds:
            kinds += "，另有" + "、".join(extra)
        elif extra and member and text:
            kinds = "、".join(extra)
        elif extra:
            kinds = ("正文未命中，命中" if drawn else "方案文字未命中，命中") + "、".join(extra)
        if len(shown) < len(found):
            kinds += f"，只返回前 {len(shown)} 条"
        images = sum(1 for card in shown if card.get("images_after"))
        note = f"{images} 段后接未转写图片（images_after）。" if images else ""
        transcripts = [card for card in shown if card.get("match") == "image_transcript"]
        cite = "引用 quote 与 section_path，不得当图纸事实。"
        if transcripts and len(transcripts) == len(shown):
            cite = f"引用须注明“{TRANSCRIPT_LABEL}”与图片位置，不得当图纸事实，不得说已核对。"
        elif transcripts:
            note += f"图片转写的命中引用时须标注“{TRANSCRIPT_LABEL}”与图片位置，不得说已核对。"
        return f"施工方案侧：{head}{kinds}。{cite}{note}"
    if not body.searched:
        if not body.unsearched:
            return f"施工方案侧：项目内还没有入库的方案，无从检索{quoted}。"
        return f"施工方案侧：抽出的参数里没有{quoted}；方案原文未能读取，正文未检索，不能据此说方案未写。"
    if not body.complete:
        return f"施工方案侧：参数和已读正文里没有{quoted}；有方案原文未读全（见 reading_coverage），不能据此说方案未写。"
    # Summaries are clipped at SUMMARY_MAX characters: what was not read is said briefly.
    figures = body.figures_unread()
    searched_figures = f"、{FIGURE_TEXT_LABEL}" if body.figure_texts else ""
    if body.media_count and body.image_counts is not None and body.image_counts["transcribed"]:
        searched = body.image_counts["transcribed"]
        unread = body.unread_images()
        tails = [f"另有 {unread} 张图片没有转写，其内容未核对"] if unread else []
        if figures:
            tails.append(figures)
        tails.append("转写可能有遗漏" if tails else "转写可能有遗漏，不能据此断言图片里没有")
        tail = "；".join(tails)
        return (
            f"施工方案侧：查过参数、正文{searched_figures}和 {searched} 张图片的模型转写（{TRANSCRIPT_LABEL}），"
            f"都没有{quoted}；{tail}。"
        )
    if body.media_count or body.figures:
        tails = []
        if body.media_count:
            cover = "（含封面）" if body.cover_media else ""
            where = "（位置见 reading_coverage.images）" if body.images and not figures else ""
            tails.append(f"另有 {body.media_count} 张嵌入图片未转写{cover}，图片内容未核对{where}")
        if figures:
            tails.append(figures)
        searched = f"参数、正文和{FIGURE_TEXT_LABEL}" if body.figure_texts else "参数和正文"
        return f"施工方案侧：查过{searched}，方案文字中没有{quoted}；{'；'.join(tails)}。"
    return f"施工方案侧：查过参数和正文，方案中没有{quoted}。"


def _summary_label(label: str) -> str:
    return label if len(label) <= SEARCH_LABEL_LIMIT else label[:SEARCH_LABEL_LIMIT - 1] + "…"


def make_plan_cross_check_executor(bound_index: Any | None = None, *, compiler_outputs_dir: Any | None = None):
    def execute_plan_cross_check(parameters: Mapping[str, Any], context: Any) -> dict[str, Any]:
        index = _resolve_index(context, bound_index)
        if index is None:
            return wrap_error(
                "plan.cross_check", "precondition_missing", "Ground 索引不存在，请先建立索引。",
            )
        catalog = drawing_catalog(compiler_outputs_dir)
        try:
            drawings = resolve_drawing_scope(parameters.get(DRAWING_IDS_FIELD), catalog)
        except DrawingScopeError as error:
            return drawing_scope_error("plan.cross_check", error)
        inbox_entry_id = str(parameters.get("inbox_entry_id") or "").strip()
        member_id = str(parameters.get("member_id") or "").strip()
        raw_types = parameters.get("param_types")
        if raw_types is not None and not isinstance(raw_types, (list, tuple)):
            return wrap_error("plan.cross_check", "invalid_args", "param_types 必须是数组。")
        wanted_types = {
            canonicalize_param_type(str(item))
            for item in (raw_types or ())
            if str(item).strip()
        }
        unknown = sorted(item for item in wanted_types if item not in PARAM_TYPES)
        if unknown:
            return wrap_error(
                "plan.cross_check",
                "invalid_args",
                "param_types 必须是闭集：" + " / ".join(PARAM_TYPES) + "。",
                details={"fields": ["param_types"], "unknown": unknown, "closed_set": list(PARAM_TYPES)},
            )
        wanted_statuses, status_error = _closed_filter(
            parameters.get("statuses"), FINDING_STATUSES, "statuses",
        )
        if status_error is not None:
            return status_error
        wanted_severities, severity_error = _closed_filter(
            parameters.get("severities"), SEVERITIES, "severities",
        )
        if severity_error is not None:
            return severity_error
        scope = _context_scope(context)
        from cdm_ir.plan.normalize import normalize_member_id

        member_norm = ""
        if member_id:
            parsed = normalize_member_id(member_id)
            member_norm = parsed["member_id_norm"] if parsed else member_id.upper()
        plan_params: list[dict[str, Any]] = []
        try:
            facts = _latest_facts(index, "plan_param", scope)
        except IncompletePlanIndexError as error:
            return _incomplete_index_error("plan.cross_check", error)
        in_plan = 0
        for item in facts:
            value = _value(item)
            if inbox_entry_id and str(value.get("inbox_entry_id") or "") != inbox_entry_id:
                continue
            in_plan += 1
            if member_norm and str(value.get("member_id_norm") or "") != member_norm:
                continue
            if wanted_types and str(value.get("param_type") or "") not in wanted_types:
                continue
            row = dict(value)
            row["fact_ref"] = str(item.get("record_id") or "")
            row["unit"] = item.get("unit") or value.get("unit")
            plan_params.append(row)
        if not plan_params:
            if in_plan:
                summary = (
                    f"施工方案侧：按所给构件/参数类型没有可对账的方案参数（方案共 {in_plan} 条参数），"
                    "未做对账，不代表一致或没有问题。"
                )
            else:
                summary = (
                    "施工方案侧：这份方案没有抽出可对账的参数，未做对账，"
                    "不能据此说方案与图纸一致或没有问题；请改用审查流程。"
                )
            return wrap_empty(
                "plan.cross_check",
                summary,
                {"findings": [], "summary_counts": summary_counts([]), "param_count": in_plan},
                next_hints=list(_NO_PARAMS_HINTS),
                recovery_hint=(
                    "改走审查流程：plan.read 读原文 → plan.locate 找图纸证据 → "
                    "review.findings.record 记录问题。"
                ),
            )
        members = {str(item.get("member_id_norm") or "") for item in plan_params}
        try:
            drawing, elsewhere = _on_drawings(_drawing_records(index, scope, members), drawings)
        except IncompletePlanIndexError as error:
            return _incomplete_index_error("plan.cross_check", error)
        findings = cross_check_params(plan_params, drawing)
        outside = elsewhere_warning(elsewhere, catalog, what="这些构件的图纸事实")
        more_hints = elsewhere_hints(elsewhere, catalog, tool="plan.cross_check", args=parameters, what="这些构件的图纸事实")
        if wanted_types:
            findings = [item for item in findings if item.param_type in wanted_types]
        if wanted_statuses:
            findings = [item for item in findings if item.status in wanted_statuses]
        if wanted_severities:
            findings = [item for item in findings if item.severity in wanted_severities]
        filtered = bool(wanted_types or wanted_statuses or wanted_severities or member_norm)
        cards_src = findings if filtered else [
            item for item in findings if item.severity in {"P0", "P1"}
        ]
        cards = [item.to_compact_card() for item in cards_src]
        card_ids = {str(item.get("finding_id") or "") for item in cards}
        finding_ids = [
            item.finding_id for item in findings if item.finding_id not in card_ids
        ]
        counts = summary_counts(findings)
        matrix = status_severity_matrix(findings)
        data = {
            "findings": cards,
            "finding_ids": finding_ids,
            "summary_counts": counts,
            "status_severity_matrix": matrix,
        }
        p0 = int(counts.get("p0") or 0)
        card_label = "过滤后卡" if filtered else "P0/P1 卡"
        summary = (
            f"对账 {len(findings)} 条（方案侧 vs 图纸侧）：一致 {counts['consistent']}，"
            f"偏差 {counts['deviation']}，图缺 {counts['missing_in_drawing']}，"
            f"方案缺 {counts['missing_in_plan']}（P0 {p0}）。"
            f"本轮给出 {len(cards)} 张{card_label}，其余 {len(finding_ids)} 条只回 finding_id。"
        )
        return wrap_ok(
            "plan.cross_check", summary, data,
            counts=empty_counts(total=len(findings), returned=len(cards), truncated=False),
            warnings=[outside] if outside else None,
            next_hints=[
                {
                    "tool": "ui.show_plan_check",
                    "why": "把 finding_id 原样传入 findings 上屏，不要对账分页空转，不要用 bash 翻溢出文件",
                },
                *more_hints,
                {"tool": "plan.search", "why": "看方案原文 quote"},
            ],
        )

    execute_plan_cross_check.capability_id = "plan.cross_check"
    execute_plan_cross_check.enabled = True
    return execute_plan_cross_check


def _intake_one(
    document: InboxDocument,
    writer: Any,
    context: Any,
    scope: RecordScope,
) -> tuple[list[str], int, list[str]]:
    doc_key = stable_id("ground.plan-doc", scope.project_ref, document.entry_id)
    latest_doc = writer.latest_fact(doc_key) if hasattr(writer, "latest_fact") else None
    if latest_doc is not None:
        existing_sha = str(
            _fact_payload(latest_doc).get("sha256")
            or getattr(latest_doc, "source_revision_hash", "")
            or ""
        )
        if (
            existing_sha
            and existing_sha == document.sha256
            and _fact_payload(latest_doc).get("parse_version") == PLAN_PARSE_VERSION
            and _has_plan_structure_claims(writer, document.entry_id)
        ):
            return _reuse_existing_plan_facts(writer, document, latest_doc)
    try:
        parsed = parse_inbox_document(document)
    except Exception:
        parsed = None
    warnings: list[str] = []
    if parsed is None:
        from cdm_ir.plan.chapter_tree import build_chapter_tree

        parsed = build_chapter_tree("", entry_id=document.entry_id, parse_status="failed")
        warnings.append("parse_failed")
    params, extract_warnings = extract_plan_params(parsed) if parsed.parse_status != "failed" else ([], [])
    claims = (
        extract_structure_plan_claims(parsed, entry_id=document.entry_id)
        if parsed.parse_status != "failed"
        else []
    )
    warnings.extend(parsed.warnings)
    warnings.extend(extract_warnings)
    if parsed.parse_status == "failed":
        params = []
    status = parsed.parse_status
    if status == "ok" and warnings:
        status = "partial"
    discipline = discipline_from_text(parsed.normalized_text)
    fact_scope = RecordScope(
        project_ref=scope.project_ref,
        drawing_ref=None,
        sheet_ref=None,
        region_ref=None,
        discipline=discipline,
    )
    revision = document.sha256
    emitted: list[str] = []
    reused = 0
    doc_value = {
        "inbox_entry_id": document.entry_id,
        "stored_name": document.stored_name,
        "original_name": document.original_name,
        "title": parsed.title or document.title,
        "media_type": document.media_type,
        "sha256": document.sha256,
        "bytes": document.bytes,
        "intake_playbook": "plan_intake",
        "parse_version": PLAN_PARSE_VERSION,
        "parse_status": status,
        "section_count": len(parsed.sections),
        "paragraph_count": len(parsed.paragraphs),
        "param_count": len(params),
        "structure_claim_count": len(claims),
        "warnings": list(dict.fromkeys(warnings)),
        "drawing_mentions": list(parsed.drawing_mentions),
    }
    # Refs are final when staged, so the whole document is one Ground append.
    facts = writer.fact_batch(context=context)
    doc_ref, doc_reused = facts.add(
        stable_key=doc_key,
        scope=fact_scope,
        fact_kind="plan_doc",
        value=doc_value,
        source_revision_hash=revision,
    )
    emitted.append(doc_ref)
    reused += int(doc_reused)
    section_refs: dict[str, str] = {}
    section_specs: list[dict[str, Any]] = []
    for section in parsed.sections:
        sec_key = stable_id(
            "ground.plan-section", fact_scope.project_ref, document.entry_id, section.path,
        )
        section_specs.append({
            "stable_key": sec_key,
            "scope": fact_scope,
            "fact_kind": "plan_section",
            "value": {
                "inbox_entry_id": document.entry_id,
                "parse_version": PLAN_PARSE_VERSION,
                "path": section.path,
                "title": section.title,
                "label": section.label,
                "trail": section.trail,
                "level": section.level,
                "parent_path": section.parent_path,
                "char_start": section.char_start,
                "char_end": section.char_end,
                "paragraph_count": len(section.paragraph_ids),
            },
            "source_revision_hash": revision,
            "input_refs": (doc_ref,),
        })
    section_results = facts.add_many(section_specs)
    for section, (sec_ref, sec_reused) in zip(parsed.sections, section_results):
        emitted.append(sec_ref)
        reused += int(sec_reused)
        section_refs[section.path] = sec_ref
    param_specs: list[dict[str, Any]] = []
    for param in params:
        path = str(param.get("section_path") or "")
        inputs = [doc_ref]
        if path in section_refs:
            inputs.append(section_refs[path])
        param_key = stable_id(
            "ground.plan-param",
            fact_scope.project_ref,
            document.entry_id,
            param["member_id_norm"],
            param["param_type"],
            param["char_start"],
        )
        payload = {
            "inbox_entry_id": document.entry_id,
            "parse_version": PLAN_PARSE_VERSION,
            "section_path": path,
            "paragraph_id": param["paragraph_id"],
            "char_start": param["char_start"],
            "char_end": param["char_end"],
            "quote": param["quote"],
            "member_raw": param["member_raw"],
            "member_id_norm": param["member_id_norm"],
            "member_family": param["member_family"],
            "param_type": param["param_type"],
            "value_raw": param["value_raw"],
            "value_norm": param["value_norm"],
            "confidence": param["confidence"],
            "rule_id": param["rule_id"],
            "grammar_layer": param["grammar_layer"],
            "label": f"{param['member_id_norm']} {param['param_type']}",
            "mark": param["member_id_norm"],
            "text": param["quote"],
        }
        if param.get("storey_id"):
            payload["storey_id"] = param["storey_id"]
        param_specs.append({
            "stable_key": param_key,
            "scope": fact_scope,
            "fact_kind": "plan_param",
            "value": payload,
            "source_revision_hash": revision,
            "input_refs": tuple(inputs),
            "unit": param.get("unit"),
        })
    for pref, preused in facts.add_many(param_specs):
        emitted.append(pref)
        reused += int(preused)
    claim_refs: list[str] = []
    claim_specs: list[dict[str, Any]] = []
    for claim in claims:
        claim_key = stable_id(
            "ground.plan-structure-claim",
            fact_scope.project_ref,
            document.entry_id,
            claim["candidate_id"],
        )
        claim_specs.append({
            "stable_key": claim_key,
            "scope": fact_scope,
            "fact_kind": "plan_structure_claim",
            "value": {
                "inbox_entry_id": document.entry_id,
                "parse_version": PLAN_PARSE_VERSION,
                "candidate": claim,
            },
            "source_revision_hash": revision,
            "input_refs": (doc_ref,),
            "unit": claim.get("unit"),
        })
    for cref, creused in facts.add_many(claim_specs):
        emitted.append(cref)
        claim_refs.append(cref)
        reused += int(creused)
    coverage_key = stable_id(
        "ground.plan-claim-coverage", fact_scope.project_ref, document.entry_id,
    )
    coverage_ref, coverage_reused = facts.add(
        stable_key=coverage_key,
        scope=fact_scope,
        fact_kind="plan_claim_coverage",
        value={
            "inbox_entry_id": document.entry_id,
            "parse_version": PLAN_PARSE_VERSION,
            "status": "partial",
            "claim_count": len(claims),
            "unresolved_count": sum(bool(item.get("unresolved")) for item in claims),
            "notes": [
                "text_and_legacy_parameter_pass_only",
                "embedded_image_ocr_coverage_not_proven",
            ],
        },
        source_revision_hash=revision,
        input_refs=(doc_ref, *claim_refs),
    )
    emitted.append(coverage_ref)
    reused += int(coverage_reused)
    facts.commit()
    return emitted, reused, warnings


def _fact_payload(fact: Any) -> dict[str, Any]:
    raw = getattr(fact, "value", None)
    if isinstance(raw, Mapping):
        payload = raw.get("payload")
        return dict(payload) if isinstance(payload, Mapping) else dict(raw)
    return {}


def _reuse_existing_plan_facts(
    writer: Any,
    document: InboxDocument,
    latest_doc: Any,
) -> tuple[list[str], int, list[str]]:
    """Same sha256: append-only no-op. Return existing refs; do not write a twin generation."""

    refs = [str(latest_doc.to_record()["record_id"])]
    entry_id = document.entry_id
    facts_of_kind = getattr(writer, "facts_of_kind", None)
    if callable(facts_of_kind):
        for kind in (
            "plan_section",
            "plan_param",
            "plan_structure_claim",
            "plan_claim_coverage",
        ):
            for fact in facts_of_kind(kind):
                if not _current_writer_fact(fact, entry_id, document.sha256):
                    continue
                ref = str(fact.to_record()["record_id"])
                if ref not in refs:
                    refs.append(ref)
    return refs, len(refs), []


def _has_plan_structure_claims(writer: Any, entry_id: str) -> bool:
    facts_of_kind = getattr(writer, "facts_of_kind", None)
    if not callable(facts_of_kind):
        return False
    return any(
        _current_writer_fact(fact, entry_id, None)
        for fact in facts_of_kind("plan_claim_coverage")
    )


def _current_writer_fact(fact: Any, entry_id: str, sha256: str | None) -> bool:
    payload = _fact_payload(fact)
    if str(payload.get("inbox_entry_id") or "") != entry_id:
        return False
    if payload.get("parse_version") != PLAN_PARSE_VERSION:
        return False
    source = str(getattr(fact, "source_revision_hash", "") or "")
    return not sha256 or not source or source == sha256


def _latest_facts(index: Any, fact_kind: str, scope: RecordScope | None) -> list[dict[str, Any]]:
    """Latest revision per stable key; plan facts only from each document's current parse.

    Re-intake after a document or parser change writes new stable keys (paths
    and offsets move) and leaves the old generation behind in append-only
    Ground; those orphans must not resurface next to the current facts.
    """

    latest = _latest_by_stable_key(index, fact_kind, scope)
    if fact_kind not in PLAN_FACT_KINDS or fact_kind == "plan_doc":
        return latest
    generations = {
        str(_value(doc).get("inbox_entry_id") or ""): _plan_generation(doc)
        for doc in _latest_by_stable_key(index, "plan_doc", scope)
    }
    return [item for item in latest if _in_current_generation(item, generations)]


def _latest_by_stable_key(
    index: Any, fact_kind: str, scope: RecordScope | None,
) -> list[dict[str, Any]]:
    project = scope.project_ref if scope else None
    rows = _query_fact_rows(index, fact_kind, project)
    latest: dict[str, dict[str, Any]] = {}
    for row in rows:
        record = row if isinstance(row.get("value"), Mapping) else index.get(str(row.get("record_id") or ""))
        if not isinstance(record, Mapping):
            continue
        key = str(record.get("stable_key") or record.get("record_id"))
        current = latest.get(key)
        if current is None or int(record.get("revision") or 0) > int(current.get("revision") or 0):
            latest[key] = dict(record)
    return list(latest.values())


def _plan_generation(record: Mapping[str, Any]) -> tuple[str, Any]:
    return str(record.get("source_revision_hash") or ""), _value(record).get("parse_version")


def _in_current_generation(
    record: Mapping[str, Any], generations: Mapping[str, tuple[str, Any]],
) -> bool:
    current = generations.get(str(_value(record).get("inbox_entry_id") or ""))
    if current is None:
        return True
    source, version = _plan_generation(record)
    if version != current[1]:
        return False
    return not source or not current[0] or source == current[0]


def _query_fact_rows(index: Any, fact_kind: str, project: str | None) -> list[dict[str, Any]]:
    records = _sqlite_fact_records(index, fact_kind, project)
    if records is not None:
        return records
    try:
        rows = index.query(
            fact_kinds=(fact_kind,), project_ref=project, limit=PLAN_FACT_QUERY_LIMIT,
        )
    except TypeError:
        rows = index.query(fact_kinds=(fact_kind,), limit=PLAN_FACT_QUERY_LIMIT)
    if len(rows) >= PLAN_FACT_QUERY_LIMIT:
        raise IncompletePlanIndexError(
            f"{fact_kind} reached generic query limit {PLAN_FACT_QUERY_LIMIT}"
        )
    return [dict(row) for row in rows if isinstance(row, Mapping)]


def _sqlite_fact_records(index: Any, fact_kind: str, project: str | None) -> list[dict[str, Any]] | None:
    database_path = getattr(index, "database_path", None)
    if database_path is None:
        return None
    try:
        path = Path(database_path)
    except TypeError:
        return None
    if not path.is_file():
        return None
    clauses = ["fact_kind = ?"]
    parameters: list[Any] = [fact_kind]
    if project is not None:
        clauses.append("project_ref = ?")
        parameters.append(project)
    try:
        with closing(sqlite3.connect(path)) as connection:
            rows = connection.execute(
                "SELECT record_id FROM facts WHERE "
                + " AND ".join(clauses)
                + " ORDER BY stable_key, revision, record_id",
                parameters,
            ).fetchall()
    except (OSError, sqlite3.Error):
        return None
    record_ids = [str(row[0]) for row in rows if row and row[0]]
    loader = getattr(index, "get_many", None)
    if callable(loader):
        loaded = loader(record_ids)
    else:
        loaded = [index.get(record_id) for record_id in record_ids]
    return [dict(item) for item in loaded if isinstance(item, Mapping)]


def _incomplete_index_error(capability_id: str, error: Exception) -> dict[str, Any]:
    return wrap_error(
        capability_id,
        "precondition_missing",
        INCOMPLETE_INDEX_MESSAGE,
        recovery_hint="使用标准 SQLite GroundIndex 或重建 Ground 索引后再查。",
        details={"reason": str(error), "query_limit": PLAN_FACT_QUERY_LIMIT},
    )


def _on_drawings(
    records: Sequence[dict[str, Any]], drawings: DrawingScope,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """The records on the named drawings (and those on none), and drawing → how many are on each
    drawing the call did not name."""

    wanted = drawings.upper()
    kept: list[dict[str, Any]] = []
    elsewhere: dict[str, int] = {}
    for record in records:
        drawing = fact_drawing_key(record)
        if drawing and drawing.upper() not in wanted:
            elsewhere[drawing] = elsewhere.get(drawing, 0) + 1
        else:
            kept.append(record)
    return kept, elsewhere


def _drawing_records(index: Any, scope: RecordScope | None, members: set[str]) -> list[dict[str, Any]]:
    project = scope.project_ref if scope else None
    found: dict[str, dict[str, Any]] = {}

    def _add(record: Mapping[str, Any] | None) -> None:
        if not record:
            return
        if str(record.get("fact_kind") or "") in PLAN_FACT_KINDS:
            return
        ref = str(record.get("record_id") or "")
        if ref:
            found[ref] = dict(record)

    for kind in ("drawing_param", "pingfa_mark", "axis_member", "sheet_catalog", "title_block"):
        for row in _query_fact_rows(index, kind, project):
            _add(row)
    for member in members:
        if not member:
            continue
        try:
            rows = index.search(member, project_ref=project, limit=40)
        except Exception:
            rows = []
        for row in rows:
            _add(index.get(str(row.get("record_id") or "")))
    return list(found.values())


def match_plan_documents(index: Any, scope: RecordScope, plan_filename: str) -> list[dict[str, Any]]:
    wanted = _nfc(plan_filename)
    if not wanted:
        return []
    hits: list[dict[str, Any]] = []
    for item in _latest_facts(index, "plan_doc", scope):
        value = _value(item)
        stored = _nfc(str(value.get("stored_name") or ""))
        original = _nfc(str(value.get("original_name") or ""))
        if wanted == stored or (original and wanted == original):
            hits.append(_doc_card(item))
    return hits


def resolve_plan_document(index: Any, scope: RecordScope, plan_filename: str) -> dict[str, Any] | None:
    hits = match_plan_documents(index, scope, plan_filename)
    if len(hits) != 1:
        return None
    return hits[0]


def _closed_filter(
    raw: Any,
    closed: tuple[str, ...],
    field: str,
) -> tuple[set[str], dict[str, Any] | None]:
    if raw is None:
        return set(), None
    if not isinstance(raw, (list, tuple)):
        return set(), wrap_error("plan.cross_check", "invalid_args", f"{field} 必须是数组。")
    wanted = {str(item).strip() for item in raw if str(item).strip()}
    unknown = sorted(item for item in wanted if item not in closed)
    if unknown:
        return set(), wrap_error(
            "plan.cross_check",
            "invalid_args",
            f"{field} 必须是闭集：" + " / ".join(closed) + "。",
            details={"fields": [field], "unknown": unknown, "closed_set": list(closed)},
        )
    return wanted, None


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", str(text or ""))


def _doc_card(record: Mapping[str, Any]) -> dict[str, Any]:
    value = _value(record)
    return {
        "inbox_entry_id": value.get("inbox_entry_id"),
        "title": value.get("title"),
        "stored_name": value.get("stored_name"),
        "original_name": value.get("original_name"),
        "media_type": value.get("media_type"),
        "parse_status": value.get("parse_status"),
        "section_count": value.get("section_count"),
        "param_count": value.get("param_count"),
        "fact_ref": record.get("record_id"),
    }


def _section_card(record: Mapping[str, Any], counts: Mapping[str, int]) -> dict[str, Any]:
    value = _value(record)
    path = str(value.get("path") or "")
    card = {
        "path": path,
        "title": value.get("title"),
        "level": value.get("level"),
        "parent_path": value.get("parent_path"),
        "param_count": counts.get(path, 0),
        "fact_ref": record.get("record_id"),
    }
    if value.get("label"):
        card["label"] = value.get("label")
    if value.get("trail"):
        card["trail"] = value.get("trail")
    return card


def _path_sort_key(path: str) -> tuple[Any, ...]:
    return tuple((0, int(part)) if part.isdigit() else (1, part) for part in path.split("."))


def _hit_card(record: Mapping[str, Any]) -> dict[str, Any]:
    value = _value(record)
    card = {
        "match": "param",
        "fact_ref": record.get("record_id"),
        "member_id_norm": value.get("member_id_norm"),
        "param_type": value.get("param_type"),
        "quote": str(value.get("quote") or "")[:SEARCH_QUOTE_LIMIT],
        "section_path": value.get("section_path"),
        "confidence": value.get("confidence"),
        "title": f"{value.get('member_id_norm')} {value.get('param_type')}",
    }
    for key in ("paragraph_id", "inbox_entry_id"):
        if value.get(key):
            card[key] = value[key]
    return card


def _value(record: Mapping[str, Any]) -> dict[str, Any]:
    raw = record.get("value")
    if not isinstance(raw, Mapping):
        return {}
    payload = raw.get("payload")
    return dict(payload) if isinstance(payload, Mapping) else dict(raw)


def _resolve_index(context: Any, bound: Any) -> Any:
    if context is not None and getattr(context, "index", None) is not None:
        return context.index
    return bound


def invoke_plan_tool(
    capability_id: str,
    parameters: Mapping[str, Any],
    *,
    index: Any,
    scope: RecordScope,
    plan_inbox: PlanInboxPort | None = None,
) -> dict[str, Any]:
    """HTTP / panel share the same executors as LLM plan.* tools.

    plan.search reads the plan text only when ``plan_inbox`` is given.
    """

    makers = {
        "plan.list": make_plan_list_executor,
        "plan.sections": make_plan_sections_executor,
        "plan.search": make_plan_search_executor,
        "plan.cross_check": make_plan_cross_check_executor,
    }
    maker = makers.get(capability_id)
    if maker is None:
        raise ValueError(f"unknown plan tool: {capability_id}")

    class _Context:
        pass

    bound = _Context()
    bound.index = index
    bound.scope = scope
    bound.writer = None
    bound.action = None
    if capability_id == "plan.search":
        executor = make_plan_search_executor(index, plan_inbox=plan_inbox)
    else:
        executor = maker(index)
    return executor(dict(parameters), bound)


def _context_scope(context: Any) -> RecordScope:
    scope = getattr(context, "scope", None)
    if isinstance(scope, RecordScope):
        return scope
    action = getattr(context, "action", None)
    if action is not None and isinstance(getattr(action, "scope", None), RecordScope):
        return action.scope
    return RecordScope(project_ref="project:unknown")


__all__ = [
    "CARD_LIMIT",
    "LayoutPlanInbox",
    "MemoryPlanInbox",
    "PlanInboxPort",
    "plan_executors",
    "invoke_plan_tool",
    "match_plan_documents",
    "resolve_plan_document",
]
