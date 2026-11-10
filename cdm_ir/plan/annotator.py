"""Create a native Word-comment copy from model-reviewed plan findings.

The source document is immutable. Callers provide review text plus an exact
source quote; this module locates the corresponding paragraph/table cell and
writes WordprocessingML comments itself. The model-facing capability therefore
has no dependency on Office, OfficeCLI, or tool documentation at evaluation
time.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from io import BytesIO
from pathlib import Path
from typing import Any, Mapping, Sequence
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

from lxml import etree

from cdm_ir.plan.normalize import normalize_plan_text


COMMENT_AUTHOR = "CADH"
COMMENT_INITIALS = "CADH"
DEFAULT_COMMENT_DATE = "2026-08-30T00:00:00Z"
MIN_FUZZY_RATIO = 0.68
MIN_MATCH_CHARS = 8
W14_PARA_ID = "{http://schemas.microsoft.com/office/word/2010/wordml}paraId"
W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
W14_NS = "http://schemas.microsoft.com/office/word/2010/wordml"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CONTENT_TYPE_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
COMMENTS_REL_TYPE = (
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/comments"
)
COMMENTS_CONTENT_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.comments+xml"
)
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"


@dataclass(frozen=True, slots=True)
class AnnotationRequest:
    finding_id: str
    comment: str
    anchor_text: str
    anchor_path: str | None = None
    severity: str | None = None
    category: str | None = None


@dataclass(frozen=True, slots=True)
class AnnotationPlacement:
    finding_id: str
    matched: bool
    anchor_path: str | None
    match_kind: str
    score: float
    comment: str
    reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "finding_id": self.finding_id,
            "matched": self.matched,
            "anchor_path": self.anchor_path,
            "match_kind": self.match_kind,
            "score": round(float(self.score), 6),
            "comment": self.comment,
            "reason": self.reason,
        }


@dataclass(frozen=True, slots=True)
class AnnotationArtifact:
    output_path: Path
    placements: tuple[AnnotationPlacement, ...]

    @property
    def matched_count(self) -> int:
        return sum(item.matched for item in self.placements)

    @property
    def unmatched_count(self) -> int:
        return len(self.placements) - self.matched_count


def annotate_docx_copy(
    source_bytes: bytes,
    output_path: str | Path,
    annotations: Sequence[AnnotationRequest],
    *,
    comment_date: str = DEFAULT_COMMENT_DATE,
) -> AnnotationArtifact:
    """Write a source-preserving copy with comments authored only by CADH.

    The model controls annotation location and review text.  Comment identity is
    platform-owned metadata and is deliberately absent from this public API.
    """

    destination = Path(output_path).expanduser().resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    anchors = _docx_text_anchors(source_bytes)
    placements = tuple(_place_annotation(item, anchors) for item in annotations)
    matched = [item for item in placements if item.matched and item.anchor_path]
    if not matched:
        return AnnotationArtifact(destination, placements)

    _write_native_comments(
        source_bytes,
        destination,
        matched,
        author=COMMENT_AUTHOR,
        initials=COMMENT_INITIALS,
        comment_date=comment_date,
    )
    return AnnotationArtifact(destination, placements)


def _write_native_comments(
    source_bytes: bytes,
    destination: Path,
    placements: Sequence[AnnotationPlacement],
    *,
    author: str,
    initials: str,
    comment_date: str,
) -> None:
    try:
        with ZipFile(BytesIO(source_bytes), "r") as source:
            infos = source.infolist()
            parts = {item.filename: source.read(item.filename) for item in infos}
    except (BadZipFile, KeyError, OSError) as error:
        raise RuntimeError("source is not a readable DOCX package") from error
    required = {
        "[Content_Types].xml",
        "word/document.xml",
        "word/_rels/document.xml.rels",
    }
    missing = sorted(required - set(parts))
    if missing:
        raise RuntimeError(f"DOCX package is missing required parts: {missing}")

    parser = etree.XMLParser(remove_blank_text=False, resolve_entities=False)
    document_root = etree.fromstring(parts["word/document.xml"], parser)
    relationships_root = etree.fromstring(
        parts["word/_rels/document.xml.rels"], parser,
    )
    content_types_root = etree.fromstring(parts["[Content_Types].xml"], parser)
    comments_root = (
        etree.fromstring(parts["word/comments.xml"], parser)
        if "word/comments.xml" in parts
        else etree.Element(_qn(W_NS, "comments"), nsmap={"w": W_NS})
    )
    next_comment_id = _next_comment_id(comments_root)
    for placement in placements:
        if not placement.anchor_path:
            continue
        target = _resolve_anchor_target(document_root, placement.anchor_path)
        if target is None:
            raise RuntimeError(
                f"resolved annotation path disappeared: {placement.anchor_path}"
            )
        paragraph, selected_run = target
        comment_id = next_comment_id
        next_comment_id += 1
        _anchor_comment(paragraph, selected_run, comment_id)
        comments_root.append(_comment_element(
            comment_id,
            placement.comment,
            author=author,
            initials=initials,
            comment_date=comment_date,
        ))

    _ensure_comments_relationship(relationships_root)
    _ensure_comments_content_type(content_types_root)
    parts["word/document.xml"] = _xml_bytes(document_root)
    parts["word/_rels/document.xml.rels"] = _xml_bytes(relationships_root)
    parts["[Content_Types].xml"] = _xml_bytes(content_types_root)
    parts["word/comments.xml"] = _xml_bytes(comments_root)

    original_names = {item.filename for item in infos}
    with ZipFile(destination, "w") as output:
        for info in infos:
            output.writestr(info, parts[info.filename])
        if "word/comments.xml" not in original_names:
            output.writestr(
                "word/comments.xml",
                parts["word/comments.xml"],
                compress_type=ZIP_DEFLATED,
            )


def _resolve_anchor_target(
    document_root: Any,
    anchor_path: str,
) -> tuple[Any, Any | None] | None:
    run_index = None
    run_match = re.search(r"/r\[(\d+)\]$", anchor_path)
    paragraph_path = anchor_path
    if run_match:
        run_index = int(run_match.group(1))
        paragraph_path = anchor_path[:run_match.start()]
    para_match = re.search(r"/p\[@paraId=([0-9A-Fa-f]+)\]$", paragraph_path)
    paragraph = None
    if para_match:
        matches = document_root.xpath(
            ".//w:p[@w14:paraId=$para_id]",
            namespaces={"w": W_NS, "w14": W14_NS},
            para_id=para_match.group(1),
        )
        paragraph = matches[0] if matches else None
    else:
        body_match = re.fullmatch(r"/body/p\[(\d+)\]", paragraph_path)
        table_match = re.fullmatch(
            r"/body/tbl\[(\d+)\]/tr\[(\d+)\]/tc\[(\d+)\]/p\[(\d+)\]",
            paragraph_path,
        )
        if body_match:
            rows = document_root.xpath("./w:body/w:p", namespaces={"w": W_NS})
            paragraph = _one_based(rows, int(body_match.group(1)))
        elif table_match:
            table_index, row_index, cell_index, paragraph_index = (
                int(value) for value in table_match.groups()
            )
            tables = document_root.xpath("./w:body/w:tbl", namespaces={"w": W_NS})
            table = _one_based(tables, table_index)
            rows = table.xpath("./w:tr", namespaces={"w": W_NS}) if table is not None else []
            row = _one_based(rows, row_index)
            cells = row.xpath("./w:tc", namespaces={"w": W_NS}) if row is not None else []
            cell = _one_based(cells, cell_index)
            paragraphs = cell.xpath("./w:p", namespaces={"w": W_NS}) if cell is not None else []
            paragraph = _one_based(paragraphs, paragraph_index)
    if paragraph is None:
        return None
    selected_run = None
    if run_index is not None:
        runs = paragraph.xpath("./w:r", namespaces={"w": W_NS})
        selected_run = _one_based(runs, run_index)
        if selected_run is None:
            return None
    return paragraph, selected_run


def _anchor_comment(paragraph: Any, selected_run: Any | None, comment_id: int) -> None:
    start = etree.Element(_qn(W_NS, "commentRangeStart"))
    start.set(_qn(W_NS, "id"), str(comment_id))
    end = etree.Element(_qn(W_NS, "commentRangeEnd"))
    end.set(_qn(W_NS, "id"), str(comment_id))
    reference_run = etree.Element(_qn(W_NS, "r"))
    properties = etree.SubElement(reference_run, _qn(W_NS, "rPr"))
    style = etree.SubElement(properties, _qn(W_NS, "rStyle"))
    style.set(_qn(W_NS, "val"), "CommentReference")
    reference = etree.SubElement(reference_run, _qn(W_NS, "commentReference"))
    reference.set(_qn(W_NS, "id"), str(comment_id))

    if selected_run is not None:
        selected_run.addprevious(start)
        selected_run.addnext(end)
        end.addnext(reference_run)
        return
    content = [
        item for item in paragraph
        if item.tag != _qn(W_NS, "pPr")
        and item.tag not in {
            _qn(W_NS, "commentRangeStart"),
            _qn(W_NS, "commentRangeEnd"),
        }
    ]
    if content:
        content[0].addprevious(start)
        content[-1].addnext(end)
        end.addnext(reference_run)
        return
    paragraph.append(start)
    paragraph.append(end)
    paragraph.append(reference_run)


def _comment_element(
    comment_id: int,
    text: str,
    *,
    author: str,
    initials: str,
    comment_date: str,
) -> Any:
    comment = etree.Element(_qn(W_NS, "comment"))
    comment.set(_qn(W_NS, "id"), str(comment_id))
    comment.set(_qn(W_NS, "author"), author)
    comment.set(_qn(W_NS, "initials"), initials)
    comment.set(_qn(W_NS, "date"), comment_date)
    for line in str(text).splitlines() or [""]:
        paragraph = etree.SubElement(comment, _qn(W_NS, "p"))
        run = etree.SubElement(paragraph, _qn(W_NS, "r"))
        node = etree.SubElement(run, _qn(W_NS, "t"))
        if line[:1].isspace() or line[-1:].isspace():
            node.set(XML_SPACE, "preserve")
        node.text = line
    return comment


def _next_comment_id(comments_root: Any) -> int:
    ids: list[int] = []
    for comment in comments_root.xpath("./w:comment", namespaces={"w": W_NS}):
        try:
            ids.append(int(comment.get(_qn(W_NS, "id"))))
        except (TypeError, ValueError):
            continue
    return max(ids, default=-1) + 1


def _ensure_comments_relationship(root: Any) -> None:
    relationships = root.xpath(
        "./pr:Relationship",
        namespaces={"pr": PKG_REL_NS},
    )
    if any(item.get("Type") == COMMENTS_REL_TYPE for item in relationships):
        return
    used = {str(item.get("Id") or "") for item in relationships}
    number = 1
    while f"rId{number}" in used:
        number += 1
    relation = etree.SubElement(root, _qn(PKG_REL_NS, "Relationship"))
    relation.set("Id", f"rId{number}")
    relation.set("Type", COMMENTS_REL_TYPE)
    relation.set("Target", "comments.xml")


def _ensure_comments_content_type(root: Any) -> None:
    overrides = root.xpath(
        "./ct:Override",
        namespaces={"ct": CONTENT_TYPE_NS},
    )
    if any(item.get("PartName") == "/word/comments.xml" for item in overrides):
        return
    override = etree.SubElement(root, _qn(CONTENT_TYPE_NS, "Override"))
    override.set("PartName", "/word/comments.xml")
    override.set("ContentType", COMMENTS_CONTENT_TYPE)


def _one_based(items: Sequence[Any], index: int) -> Any | None:
    return items[index - 1] if 1 <= index <= len(items) else None


def _qn(namespace: str, local_name: str) -> str:
    return f"{{{namespace}}}{local_name}"


def _xml_bytes(root: Any) -> bytes:
    return etree.tostring(
        root,
        encoding="UTF-8",
        xml_declaration=True,
        standalone=True,
    )


def annotation_request(raw: Mapping[str, Any]) -> AnnotationRequest:
    finding_id = str(raw.get("finding_id") or "").strip()
    comment = str(raw.get("comment") or "").strip()
    anchor_text = str(raw.get("anchor_text") or "").strip()
    anchor_path = str(raw.get("anchor_path") or raw.get("anchor") or "").strip() or None
    if not finding_id or not comment or not (anchor_text or anchor_path):
        raise ValueError(
            "annotation requires finding_id, comment, and anchor_text or anchor_path"
        )
    severity = str(raw.get("severity") or "").strip() or None
    category = str(raw.get("category") or "").strip() or None
    prefix = "".join(
        f"[{value}]" for value in (severity, category) if value
    )
    rendered = f"{prefix} {comment}".strip()
    if finding_id not in rendered:
        rendered += f"\n审查编号：{finding_id}"
    return AnnotationRequest(
        finding_id=finding_id,
        comment=rendered,
        anchor_text=anchor_text,
        anchor_path=anchor_path,
        severity=severity,
        category=category,
    )


def _docx_text_anchors(data: bytes) -> list[dict[str, str]]:
    try:
        from docx import Document
        from docx.oxml.table import CT_Tbl
        from docx.oxml.text.paragraph import CT_P
        from docx.table import Table
        from docx.text.paragraph import Paragraph
    except ImportError as error:
        raise RuntimeError("python-docx is unavailable") from error

    document = Document(BytesIO(data))
    anchors: list[dict[str, str]] = []
    body_paragraph = 0
    body_table = 0
    for child in document.element.body.iterchildren():
        if isinstance(child, CT_P):
            body_paragraph += 1
            paragraph = Paragraph(child, document)
            _add_paragraph_anchors(
                anchors, f"/body/p[{body_paragraph}]", paragraph,
            )
            continue
        if not isinstance(child, CT_Tbl):
            continue
        body_table += 1
        table = Table(child, document)
        seen_cells: set[int] = set()
        for row_index, row in enumerate(table.rows, start=1):
            for cell_index, cell in enumerate(row.cells, start=1):
                identity = id(cell._tc)
                if identity in seen_cells:
                    continue
                seen_cells.add(identity)
                for paragraph_index, paragraph in enumerate(cell.paragraphs, start=1):
                    path = (
                        f"/body/tbl[{body_table}]/tr[{row_index}]/"
                        f"tc[{cell_index}]/p[{paragraph_index}]"
                    )
                    _add_paragraph_anchors(anchors, path, paragraph)
    return anchors


def _add_paragraph_anchors(
    anchors: list[dict[str, str]],
    positional_path: str,
    paragraph: Any,
) -> None:
    _add_anchor(anchors, positional_path, paragraph.text, allow_empty=True)
    para_id = str(paragraph._p.get(W14_PARA_ID) or "").strip()
    if not para_id:
        return
    if positional_path.startswith("/body/p["):
        stable_path = f"/body/p[@paraId={para_id}]"
    else:
        stable_path = positional_path.rsplit("/p[", 1)[0] + f"/p[@paraId={para_id}]"
    _add_anchor(anchors, stable_path, paragraph.text, allow_empty=True)
    for index, run in enumerate(paragraph.runs, start=1):
        _add_anchor(
            anchors,
            f"{stable_path}/r[{index}]",
            run.text,
            allow_empty=True,
        )


def _add_anchor(
    anchors: list[dict[str, str]],
    path: str,
    text: str,
    *,
    allow_empty: bool = False,
) -> None:
    normalized = _match_text(text)
    if not normalized and not allow_empty:
        return
    anchors.append({"path": path, "text": text, "normalized": normalized})


def _place_annotation(
    request: AnnotationRequest,
    anchors: Sequence[Mapping[str, str]],
) -> AnnotationPlacement:
    if request.anchor_path:
        exact_path = next(
            (item for item in anchors if item.get("path") == request.anchor_path),
            None,
        )
        if exact_path is not None:
            return AnnotationPlacement(
                request.finding_id, True, request.anchor_path, "exact_path", 1.0,
                request.comment,
            )
    needle = _match_text(request.anchor_text)
    if len(needle) < MIN_MATCH_CHARS:
        return AnnotationPlacement(
            request.finding_id, False, None, "none", 0.0, request.comment,
            "anchor_text_too_short",
        )
    exact: list[tuple[int, Mapping[str, str]]] = []
    for item in anchors:
        haystack = str(item.get("normalized") or "")
        if needle in haystack or (len(haystack) >= MIN_MATCH_CHARS and haystack in needle):
            exact.append((min(len(needle), len(haystack)), item))
    if exact:
        exact.sort(key=lambda row: (-row[0], str(row[1].get("path") or "")))
        item = exact[0][1]
        return AnnotationPlacement(
            request.finding_id, True, str(item["path"]), "exact_text", 1.0,
            request.comment,
        )

    scored: list[tuple[float, int, Mapping[str, str]]] = []
    for item in anchors:
        haystack = str(item.get("normalized") or "")
        matcher = SequenceMatcher(None, needle, haystack, autojunk=False)
        block = matcher.find_longest_match()
        scored.append((matcher.ratio(), block.size, item))
    scored.sort(key=lambda row: (-row[0], -row[1], str(row[2].get("path") or "")))
    if not scored or scored[0][0] < MIN_FUZZY_RATIO or scored[0][1] < MIN_MATCH_CHARS:
        return AnnotationPlacement(
            request.finding_id, False, None, "none",
            scored[0][0] if scored else 0.0,
            request.comment,
            "anchor_text_not_found",
        )
    score, _block, item = scored[0]
    return AnnotationPlacement(
        request.finding_id, True, str(item["path"]), "fuzzy_text", score,
        request.comment,
    )


def _match_text(value: Any) -> str:
    normalized = normalize_plan_text(str(value or "")).casefold()
    return re.sub(r"[\s\u3000]+", "", normalized)


__all__ = [
    "AnnotationArtifact",
    "AnnotationPlacement",
    "AnnotationRequest",
    "annotate_docx_copy",
    "annotation_request",
]
