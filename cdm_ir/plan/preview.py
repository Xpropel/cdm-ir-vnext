"""Read-only OOXML preview parser for uploaded and annotated DOCX construction plans.

Parses WordprocessingML (document.xml, comments.xml, relationships, media) into a
structured block stream so the CADH desktop UI can display original plans and
annotated review copies side-by-side with inline comment highlights and embedded images.
"""

from __future__ import annotations

import mimetypes
import re
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import quote
from zipfile import BadZipFile, ZipFile

from lxml import etree

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
V_NS = "urn:schemas-microsoft-com:vml"
PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"

_TAG_P = f"{{{W_NS}}}p"
_TAG_PPR = f"{{{W_NS}}}pPr"
_TAG_PSTYLE = f"{{{W_NS}}}pStyle"
_TAG_OUTLINE = f"{{{W_NS}}}outlineLvl"
_TAG_R = f"{{{W_NS}}}r"
_TAG_RPR = f"{{{W_NS}}}rPr"
_TAG_B = f"{{{W_NS}}}b"
_TAG_T = f"{{{W_NS}}}t"
_TAG_TAB = f"{{{W_NS}}}tab"
_TAG_BR = f"{{{W_NS}}}br"
_TAG_TBL = f"{{{W_NS}}}tbl"
_TAG_TR = f"{{{W_NS}}}tr"
_TAG_TC = f"{{{W_NS}}}tc"
_TAG_TCPR = f"{{{W_NS}}}tcPr"
_TAG_GRIDSPAN = f"{{{W_NS}}}gridSpan"
_TAG_VMERGE = f"{{{W_NS}}}vMerge"
_TAG_HYPERLINK = f"{{{W_NS}}}hyperlink"
_TAG_COMMENT_START = f"{{{W_NS}}}commentRangeStart"
_TAG_COMMENT_END = f"{{{W_NS}}}commentRangeEnd"
_TAG_COMMENT_REF = f"{{{W_NS}}}commentReference"
_TAG_FLDSIMPLE = f"{{{W_NS}}}fldSimple"
_TAG_INSTRTEXT = f"{{{W_NS}}}instrText"
_TAG_DEL = f"{{{W_NS}}}del"
_TAG_DELTEXT = f"{{{W_NS}}}delText"
_TAG_BLIP = f"{{{A_NS}}}blip"
_TAG_IMAGEDATA = f"{{{V_NS}}}imagedata"

_ATTR_VAL = f"{{{W_NS}}}val"
_ATTR_ID = f"{{{W_NS}}}id"
_ATTR_AUTHOR = f"{{{W_NS}}}author"
_ATTR_DATE = f"{{{W_NS}}}date"
_ATTR_R_EMBED = f"{{{R_NS}}}embed"
_ATTR_R_ID = f"{{{R_NS}}}id"

_HEADING_STYLE_RE = re.compile(r"^(?:heading|标题)\s*(\d+)$", re.IGNORECASE)
_CN_MAJOR_RE = re.compile(r"^[一二三四五六七八九十]+、\s*\S+")
_NUM_SEC_RE = re.compile(r"^(\d+(?:\.\d+){1,2})\s*[\u4e00-\u9fffA-Za-z]")
_SEVERITY_TAG_RE = re.compile(
    r"^\s*\[(critical|high|medium|low|info)\](?:\[([a-z0-9_]+)\])?\s*",
    re.IGNORECASE,
)
_CN_SEVERITY_RE = re.compile(r"【(严重|高|中|低)(?:[·・][^】]+)?】")
_SHEET_NUM_RE = re.compile(r"(?<!\d)(\d{1,2}/\d{2})(?!\d)")
_MEDIA_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".svg": "image/svg+xml",
}


def list_plan_annotations(project_root: Path, project_id: str) -> list[dict[str, Any]]:
    """List annotated DOCX files under ``<project>/artifacts/plan-annotations`` newest first."""
    ann_dir = (project_root / "artifacts" / "plan-annotations").resolve()
    if not ann_dir.is_dir():
        return []
    entries: list[tuple[float, dict[str, Any]]] = []
    for path in ann_dir.iterdir():
        if not path.is_file() or not path.name.casefold().endswith(".docx"):
            continue
        if path.name.startswith("~$"):
            continue
        try:
            stat = path.stat()
            comment_count = _count_docx_comments(path)
        except OSError:
            continue
        mtime = stat.st_mtime
        entries.append((
            mtime,
            {
                "stored_name": path.name,
                "title": path.stem,
                "size_bytes": stat.st_size,
                "comment_count": comment_count,
                "modified_at": datetime.fromtimestamp(mtime, tz=timezone.utc).isoformat(),
                "download_url": (
                    f"/api/v1/projects/{quote(project_id, safe='')}"
                    f"/artifacts/plan-annotations/{quote(path.name, safe='')}"
                ),
            },
        ))
    entries.sort(key=lambda item: item[0], reverse=True)
    return [row for _, row in entries]


def _count_docx_comments(path: Path) -> int:
    try:
        with ZipFile(path, "r") as zf:
            if "word/comments.xml" not in zf.namelist():
                return 0
            root = etree.fromstring(
                zf.read("word/comments.xml"),
                etree.XMLParser(resolve_entities=False),
            )
            return len(root.findall(f"./{{{W_NS}}}comment"))
    except (BadZipFile, KeyError, OSError, etree.XMLSyntaxError):
        return 0


def read_docx_media(docx_bytes: bytes, media_name: str) -> tuple[bytes, str] | None:
    """Safely extract ``word/media/<media_name>`` from a DOCX archive."""
    clean = str(media_name or "").strip()
    if not clean or "/" in clean or "\\" in clean or ".." in clean:
        return None
    target = f"word/media/{clean}"
    try:
        with ZipFile(BytesIO(docx_bytes), "r") as zf:
            if target not in zf.namelist():
                return None
            raw = zf.read(target)
    except (BadZipFile, KeyError, OSError):
        return None
    ext = Path(clean).suffix.lower()
    ctype = _MEDIA_TYPES.get(ext) or mimetypes.guess_type(clean)[0] or "application/octet-stream"
    return raw, ctype


def _normalize_severity(tag: str | None, text: str) -> str | None:
    if tag:
        low = tag.lower()
        if low in {"critical", "high", "medium", "low"}:
            return low
    m = _CN_SEVERITY_RE.search(text)
    if m:
        return {"严重": "critical", "高": "high", "中": "medium", "低": "low"}.get(m.group(1))
    return None


def _parse_comments(zf: ZipFile) -> dict[str, dict[str, Any]]:
    if "word/comments.xml" not in zf.namelist():
        return {}
    parser = etree.XMLParser(resolve_entities=False)
    root = etree.fromstring(zf.read("word/comments.xml"), parser)
    out: dict[str, dict[str, Any]] = {}
    for el in root.findall(f"./{{{W_NS}}}comment"):
        cid = str(el.get(_ATTR_ID) or "").strip()
        if not cid:
            continue
        author = str(el.get(_ATTR_AUTHOR) or "CADH")
        date = str(el.get(_ATTR_DATE) or "")
        paras: list[str] = []
        for p in el.findall(f".//{_TAG_P}"):
            t = "".join(node.text or "" for node in p.findall(f".//{_TAG_T}")).strip()
            if t:
                paras.append(t)
        raw_text = "\n".join(paras).strip()
        sev_tag = None
        cat_tag = None
        display_text = raw_text
        m = _SEVERITY_TAG_RE.match(raw_text)
        if m:
            sev_tag = m.group(1)
            cat_tag = m.group(2)
            display_text = raw_text[m.end():].strip() or raw_text
        severity = _normalize_severity(sev_tag, display_text)
        sheet_refs = list(dict.fromkeys(_SHEET_NUM_RE.findall(display_text)))
        out[cid] = {
            "id": cid,
            "author": author,
            "date": date,
            "severity": severity,
            "category": cat_tag,
            "text": display_text,
            "sheet_refs": sheet_refs,
            "block_id": None,
        }
    return out


def _parse_rels(zf: ZipFile) -> dict[str, str]:
    rel_path = "word/_rels/document.xml.rels"
    if rel_path not in zf.namelist():
        return {}
    parser = etree.XMLParser(resolve_entities=False)
    root = etree.fromstring(zf.read(rel_path), parser)
    mapping: dict[str, str] = {}
    for rel in root.findall(f"./{{{PKG_REL_NS}}}Relationship"):
        rid = rel.get("Id")
        target = rel.get("Target") or ""
        if rid and target:
            mapping[rid] = target
    return mapping


def _detect_heading_level(p_el: Any, text: str) -> int | None:
    stripped = text.strip()
    if not stripped or len(stripped) > 80:
        return None
    ppr = p_el.find(_TAG_PPR)
    if ppr is not None:
        style_el = ppr.find(_TAG_PSTYLE)
        if style_el is not None:
            val = str(style_el.get(_ATTR_VAL) or "").strip()
            if val.casefold().startswith("toc"):
                return None
            m = _HEADING_STYLE_RE.match(val)
            if m:
                return min(4, max(1, int(m.group(1))))
            if val in {"1", "2", "3", "4"}:
                return int(val)
        outline_el = ppr.find(_TAG_OUTLINE)
        if outline_el is not None:
            raw_lvl = str(outline_el.get(_ATTR_VAL) or "").strip()
            if raw_lvl.isdigit() and int(raw_lvl) <= 3:
                return int(raw_lvl) + 1
    if _CN_MAJOR_RE.match(stripped) and "。" not in stripped:
        return 1
    m_num = _NUM_SEC_RE.match(stripped)
    if m_num and "。" not in stripped and len(stripped) <= 42:
        dots = m_num.group(1).count(".")
        return min(3, dots + 1)
    return None


def _is_toc_paragraph(p_el: Any) -> bool:
    ppr = p_el.find(_TAG_PPR)
    if ppr is not None:
        style_el = ppr.find(_TAG_PSTYLE)
        if style_el is not None:
            val = str(style_el.get(_ATTR_VAL) or "").strip().casefold()
            if val.startswith("toc") or val.startswith("目录"):
                return True
    for instr in p_el.findall(f".//{_TAG_INSTRTEXT}"):
        txt = (instr.text or "").upper()
        if "PAGEREF" in txt or "TOC " in txt:
            return True
    return False


def _media_name_from_target(target: str) -> str | None:
    norm = target.replace("\\", "/").lstrip("/")
    if norm.startswith("word/"):
        norm = norm[5:]
    if not norm.startswith("media/"):
        return None
    name = norm[len("media/"):]
    if not name or "/" in name or ".." in name:
        return None
    ext = Path(name).suffix.lower()
    if ext not in _MEDIA_TYPES:
        return None
    return name


def _extract_paragraph_content(
    p_el: Any,
    active_comments: set[str],
    rels: dict[str, str],
    media_url_for: Any,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """Walk a ``w:p`` extracting text segments, embedded images, and touched comment IDs."""
    segments: list[dict[str, Any]] = []
    images: list[dict[str, Any]] = []
    touched_comments: list[str] = []

    def mark_comment(cid: str) -> None:
        if cid and cid not in touched_comments:
            touched_comments.append(cid)

    def push_text(text: str, bold: bool) -> None:
        if not text:
            return
        cids = sorted(active_comments)
        for cid in cids:
            mark_comment(cid)
        if (
            segments
            and segments[-1]["bold"] == bold
            and segments[-1]["comment_ids"] == cids
        ):
            segments[-1]["text"] += text
        else:
            segments.append({"text": text, "bold": bold, "comment_ids": cids})

    def walk(node: Any) -> None:
        tag = node.tag
        if tag == _TAG_DEL or tag == _TAG_DELTEXT or tag == _TAG_INSTRTEXT:
            return
        if tag == _TAG_COMMENT_START:
            cid = str(node.get(_ATTR_ID) or "").strip()
            if cid:
                active_comments.add(cid)
                mark_comment(cid)
            return
        if tag == _TAG_COMMENT_END:
            cid = str(node.get(_ATTR_ID) or "").strip()
            if cid:
                active_comments.discard(cid)
                mark_comment(cid)
            return
        if tag == _TAG_COMMENT_REF:
            cid = str(node.get(_ATTR_ID) or "").strip()
            if cid:
                mark_comment(cid)
            return
        if tag == _TAG_R:
            rpr = node.find(_TAG_RPR)
            bold = False
            if rpr is not None:
                b_el = rpr.find(_TAG_B)
                if b_el is not None:
                    b_val = str(b_el.get(_ATTR_VAL) or "true").casefold()
                    bold = b_val not in {"0", "false", "off"}
            for child in node:
                ctag = child.tag
                if ctag == _TAG_T:
                    push_text(child.text or "", bold)
                elif ctag == _TAG_TAB:
                    push_text("  ", bold)
                elif ctag == _TAG_BR:
                    push_text("\n", bold)
                elif ctag == _TAG_COMMENT_REF:
                    cid = str(child.get(_ATTR_ID) or "").strip()
                    if cid:
                        mark_comment(cid)
                else:
                    for blip in child.findall(f".//{_TAG_BLIP}"):
                        rid = blip.get(_ATTR_R_EMBED)
                        target = rels.get(rid or "", "")
                        mname = _media_name_from_target(target)
                        if mname:
                            images.append({
                                "media_name": mname,
                                "url": media_url_for(mname),
                                "comment_ids": sorted(active_comments),
                            })
                    for imgdata in child.findall(f".//{_TAG_IMAGEDATA}"):
                        rid = imgdata.get(_ATTR_R_ID)
                        target = rels.get(rid or "", "")
                        mname = _media_name_from_target(target)
                        if mname:
                            images.append({
                                "media_name": mname,
                                "url": media_url_for(mname),
                                "comment_ids": sorted(active_comments),
                            })
            return
        if tag in {_TAG_HYPERLINK, _TAG_FLDSIMPLE}:
            for child in node:
                walk(child)
            return
        # Handle nested paragraphs inside textboxes or fallback containers only at direct run level
        for child in node:
            if child.tag in {
                _TAG_R,
                _TAG_COMMENT_START,
                _TAG_COMMENT_END,
                _TAG_COMMENT_REF,
                _TAG_HYPERLINK,
                _TAG_FLDSIMPLE,
            }:
                walk(child)

    for child in p_el:
        walk(child)

    return segments, images, touched_comments


def _parse_table(
    tbl_el: Any,
    block_id: str,
    active_comments: set[str],
    rels: dict[str, str],
    media_url_for: Any,
) -> dict[str, Any]:
    raw_rows: list[list[dict[str, Any]]] = []
    table_comments: list[str] = []

    for tr in tbl_el.findall(f"./{_TAG_TR}"):
        row_cells: list[dict[str, Any]] = []
        col_cursor = 0
        for tc in tr.findall(f"./{_TAG_TC}"):
            tcpr = tc.find(_TAG_TCPR)
            col_span = 1
            vmerge_state: str | None = None
            if tcpr is not None:
                gs = tcpr.find(_TAG_GRIDSPAN)
                if gs is not None:
                    val = str(gs.get(_ATTR_VAL) or "").strip()
                    if val.isdigit() and int(val) > 1:
                        col_span = int(val)
                vm = tcpr.find(_TAG_VMERGE)
                if vm is not None:
                    vval = str(vm.get(_ATTR_VAL) or "").strip().casefold()
                    vmerge_state = "restart" if vval == "restart" else "continue"

            cell_paras: list[dict[str, Any]] = []
            cell_images: list[dict[str, Any]] = []
            cell_cids: list[str] = []
            for p in tc.findall(f"./{_TAG_P}"):
                segs, imgs, cids = _extract_paragraph_content(p, active_comments, rels, media_url_for)
                for cid in cids:
                    if cid not in cell_cids:
                        cell_cids.append(cid)
                    if cid not in table_comments:
                        table_comments.append(cid)
                txt = "".join(s["text"] for s in segs).strip()
                if txt:
                    cell_paras.append({"segments": segs})
                cell_images.extend(imgs)

            row_cells.append({
                "col": col_cursor,
                "col_span": col_span,
                "row_span": 1,
                "vmerge": vmerge_state,
                "paragraphs": cell_paras,
                "images": cell_images,
                "comment_ids": cell_cids,
            })
            col_cursor += col_span
        if row_cells:
            raw_rows.append(row_cells)

    # Resolve vertical merges into row_span and drop continued placeholder cells
    active_vmerge: dict[int, dict[str, Any]] = {}
    resolved_rows: list[list[dict[str, Any]]] = []
    for row in raw_rows:
        out_row: list[dict[str, Any]] = []
        for cell in row:
            col = cell["col"]
            vstate = cell.pop("vmerge")
            cell.pop("col")
            if vstate == "continue" and col in active_vmerge:
                active_vmerge[col]["row_span"] += 1
                continue
            if vstate == "restart":
                active_vmerge[col] = cell
            else:
                active_vmerge.pop(col, None)
            out_row.append(cell)
        if out_row:
            resolved_rows.append(out_row)

    return {
        "kind": "table",
        "id": block_id,
        "rows": resolved_rows,
        "comment_ids": table_comments,
    }


def parse_docx_preview(
    docx_bytes: bytes,
    *,
    media_url_for: Any,
    title: str,
    filename: str,
    source: str,
    download_url: str | None = None,
) -> dict[str, Any]:
    """Parse a DOCX file into structured preview blocks, TOC, and native Word comments."""
    try:
        with ZipFile(BytesIO(docx_bytes), "r") as zf:
            if "word/document.xml" not in zf.namelist():
                raise ValueError("DOCX 缺少 word/document.xml")
            parser = etree.XMLParser(resolve_entities=False)
            doc_root = etree.fromstring(zf.read("word/document.xml"), parser)
            rels = _parse_rels(zf)
            comments_map = _parse_comments(zf)
    except (BadZipFile, KeyError, etree.XMLSyntaxError) as exc:
        raise ValueError(f"无法解析 DOCX 文档: {exc}") from exc

    body = doc_root.find(f"./{{{W_NS}}}body")
    if body is None:
        raise ValueError("DOCX 缺少正文节点")

    blocks: list[dict[str, Any]] = []
    toc: list[dict[str, Any]] = []
    active_comments: set[str] = set()
    seq = 0

    def next_id() -> str:
        nonlocal seq
        seq += 1
        return f"b-{seq}"

    def bind_comments(block_id: str, cids: list[str]) -> None:
        for cid in cids:
            comment = comments_map.get(cid)
            if comment is not None and comment["block_id"] is None:
                comment["block_id"] = block_id

    for child in body:
        if child.tag == _TAG_P:
            if _is_toc_paragraph(child):
                continue
            segments, images, cids = _extract_paragraph_content(
                child, active_comments, rels, media_url_for,
            )
            full_text = "".join(seg["text"] for seg in segments).strip()
            if full_text:
                bid = next_id()
                level = _detect_heading_level(child, full_text)
                if level is not None:
                    blocks.append({
                        "kind": "heading",
                        "id": bid,
                        "level": level,
                        "text": full_text,
                        "segments": segments,
                        "comment_ids": cids,
                    })
                    toc.append({"block_id": bid, "level": level, "text": full_text})
                else:
                    blocks.append({
                        "kind": "paragraph",
                        "id": bid,
                        "segments": segments,
                        "comment_ids": cids,
                    })
                bind_comments(bid, cids)
            for img in images:
                ibid = next_id()
                img_cids = list(dict.fromkeys([*(img.get("comment_ids") or []), *([] if full_text else cids)]))
                blocks.append({
                    "kind": "image",
                    "id": ibid,
                    "media_name": img["media_name"],
                    "url": img["url"],
                    "comment_ids": img_cids,
                })
                bind_comments(ibid, img_cids)
        elif child.tag == _TAG_TBL:
            bid = next_id()
            table_block = _parse_table(child, bid, active_comments, rels, media_url_for)
            if table_block["rows"]:
                blocks.append(table_block)
                bind_comments(bid, table_block["comment_ids"])

    # Order comments by document block order (fallback to numeric id)
    block_order = {block["id"]: idx for idx, block in enumerate(blocks)}

    def comment_sort_key(c: dict[str, Any]) -> tuple[int, int]:
        pos = block_order.get(c["block_id"], 10**9)
        cid_num = int(c["id"]) if str(c["id"]).isdigit() else 10**9
        return (pos, cid_num)

    ordered_comments = sorted(comments_map.values(), key=comment_sort_key)

    return {
        "source": source,
        "title": title,
        "filename": filename,
        "download_url": download_url,
        "toc": toc,
        "blocks": blocks,
        "comments": ordered_comments,
        "counts": {
            "blocks": len(blocks),
            "toc": len(toc),
            "comments": len(ordered_comments),
            "images": sum(1 for b in blocks if b["kind"] == "image"),
            "tables": sum(1 for b in blocks if b["kind"] == "table"),
        },
    }
