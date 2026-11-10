"""索引泡 ↔ 目标详图页/详图区。图号函数，禁止就近猜页。

泡→页与页→泡两个方向都可查。剖切符号若只有页名、没有回边，标 dual=one_way。
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Mapping, Sequence

from cdm_ir.evidence.compat import consumed_presenter_fingerprint, write_artifact_manifest
from cdm_ir.extractors.common.index_bubble import (
    _DRAWING_NO_RE,
    _SEQ_NO_RE,
    load_published_index_bubbles,
)
from cdm_ir.primitives.paper_symbol import ROLE_DETAIL_SYMBOL, SAME_AS_MARKERS, paper_circle_role

SCHEMA_ID = "cdm.index_crossref/1.0.0"
SCHEMA_VERSION = "1.0.0"
LINK_SCHEMA = "cdm.index_crossref_link/1.0.0"
RULE_ID = "index_crossref"
FORBIDDEN_BASIS = frozenset({"nearest_text", "nearest_object", "layer_name", "color"})
SECTION_MARK_RE = re.compile(r"^(\d{1,2})-(\d{1,2})$")
SECTION_TITLE_RE = re.compile(r"(\d{1,2}-\d{1,2})\s*剖面")


def collect_index_crossref(destination: str | Path) -> dict[str, Any]:
    """每个已发布泡必属 has_target_page / has_target_detail / unresolved 之一。"""

    root = Path(destination).expanduser().resolve()
    bubbles = load_published_index_bubbles(root)
    sheets = _load_sheets(root)
    pages = {
        str(item.get("drawing_number") or "").strip().upper(): item
        for item in sheets
        if str(item.get("drawing_number") or "").strip()
    }
    revision = _revision_key(root, bubbles)
    slim: list[dict[str, Any]] = []
    links: list[dict[str, Any]] = []
    by_bubble: dict[str, str] = {}
    by_page: dict[str, list[str]] = {}
    for index, bubble in enumerate(bubbles):
        key = _bubble_key(bubble)
        link = _resolve_link(bubble, pages, bubbles, revision, index)
        slim.append(_slim_bubble(bubble, revision, index))
        if link is None:
            by_bubble[key] = ""
            continue
        links.append(link)
        by_bubble[key] = str(link["link_id"])
        target = str((link.get("right") or {}).get("drawing_number") or "")
        if target:
            by_page.setdefault(target, []).append(str(link["link_id"]))
    has_page = sum(1 for item in slim if item.get("status") == "has_target_page")
    has_detail = sum(1 for item in slim if item.get("status") == "has_target_detail")
    unresolved = sum(1 for item in slim if item.get("status") == "unresolved")
    if has_page + has_detail + unresolved != len(slim):
        raise RuntimeError("index_crossref 对账守恒失败")
    evidence = _merge_refs(
        [item.get("evidence_refs") or () for item in slim[:8]]
        + [item.get("evidence_refs") or () for item in links[:8]]
    )
    source = next(
        (item for item in evidence if str(item).startswith("source-record:libredwg:")),
        f"source-record:libredwg:{revision}:{_token_handle('crossref')}",
    )
    gate = _collection_gate(root)
    return {
        "schema_id": SCHEMA_ID,
        "schema_version": SCHEMA_VERSION,
        "source_record_id": source,
        "occurrence_id": "occurrence:index_crossref",
        "object_type": "IndexCrossref",
        "status": "resolved" if slim else "empty",
        "bubbles": slim,
        "links": links,
        "by_bubble": dict(sorted(by_bubble.items())),
        "by_page": {key: value for key, value in sorted(by_page.items())},
        "counts": {
            "published": len(slim),
            "has_target_page": has_page,
            "has_target_detail": has_detail,
            "unresolved": unresolved,
            "non_bubble": int((gate.get("rejected") or {}).get("axis_extension_bubble") or 0)
            + int((gate.get("rejected") or {}).get("rebar_tag") or 0)
            + int((gate.get("rejected") or {}).get("not_index_role") or 0),
            "bound_links": len([item for item in links if item.get("status") == "bound"]),
        },
        "collection_gate": gate,
        "evidence_refs": evidence,
    }


def run_project_index_crossref(destination: str | Path) -> dict[str, Any]:
    root = Path(destination).expanduser().resolve()
    payload = collect_index_crossref(root)
    folder = root / "components" / "index_crossref"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "observations.json"
    path.write_text(_dump(payload), encoding="utf-8")
    consumed = consumed_presenter_fingerprint(root)
    bubble_manifest = root / "components" / "index_bubble" / "manifest.json"
    if bubble_manifest.is_file():
        try:
            digest = json.loads(bubble_manifest.read_text(encoding="utf-8")).get(
                "artifact_fingerprint"
            )
        except (OSError, json.JSONDecodeError):
            digest = ""
        if digest:
            consumed["index_bubble"] = str(digest)
    write_artifact_manifest(
        folder / "manifest.json",
        extractor_id="index_crossref",
        schema_ids=[SCHEMA_ID, LINK_SCHEMA],
        artifact_path=path,
        consumed=consumed,
        extra={
            "id": "index_crossref",
            "status": payload.get("status"),
            "record_count": (payload.get("counts") or {}).get("published"),
            "bound_links": (payload.get("counts") or {}).get("bound_links"),
        },
        role="truth",
    )
    return {
        "id": "index_crossref",
        "status": payload.get("status"),
        "record_count": (payload.get("counts") or {}).get("published"),
        "bound_links": (payload.get("counts") or {}).get("bound_links"),
        "source": str(path),
    }


def parse_target_drawing(mark: str) -> tuple[str, str | None] | None:
    """D01-1 → (D01, 1)；M01 → (M01, None)。纯数字轴号不是图号。"""

    text = str(mark or "").strip()
    if not text:
        return None
    if SECTION_MARK_RE.fullmatch(text):
        return None
    if _DRAWING_NO_RE.fullmatch(text):
        return text.upper(), None
    if "-" not in text:
        return None
    left, right = text.rsplit("-", 1)
    if _DRAWING_NO_RE.fullmatch(left) and _SEQ_NO_RE.fullmatch(right):
        return left.upper(), right
    return None


def _resolve_link(
    bubble: Mapping[str, Any],
    pages: Mapping[str, Mapping[str, Any]],
    bubbles: Sequence[Mapping[str, Any]],
    revision: str,
    index: int,
) -> dict[str, Any] | None:
    mark = str(bubble.get("mark") or "").strip()
    source_page = str(bubble.get("drawing_number") or "").strip().upper()
    parsed = parse_target_drawing(mark)
    if parsed is not None:
        drawing, sequence = parsed
        page = pages.get(drawing)
        if page is not None:
            return _bound_link(
                bubble,
                page,
                revision,
                index,
                target_kind="page",
                sequence=sequence,
                basis="drawing_number_mark",
                dual="two_way",
            )
    section = SECTION_MARK_RE.fullmatch(mark)
    if section is not None:
        hits = [
            item
            for item in pages.values()
            if _title_has_section(item.get("title"), mark)
        ]
        if len(hits) == 1:
            return _bound_link(
                bubble,
                hits[0],
                revision,
                index,
                target_kind="page",
                sequence=section.group(2),
                basis="section_title",
                dual="one_way",
            )
    if _bubble_has_same_as(bubble):
        detail = _unique_same_page_detail(bubble, bubbles)
        if detail is not None:
            return _bound_link(
                bubble,
                {
                    "drawing_number": source_page,
                    "sheet_id": detail.get("sheet_ref"),
                    "source_record_id": detail.get("source_record_id"),
                    "occurrence_id": detail.get("occurrence_id"),
                },
                revision,
                index,
                target_kind="detail_region",
                sequence=mark,
                basis="same_page_same_as",
                dual="two_way",
                right_source=detail,
            )
    return None


def _bound_link(
    bubble: Mapping[str, Any],
    page: Mapping[str, Any],
    revision: str,
    index: int,
    *,
    target_kind: str,
    sequence: str | None,
    basis: str,
    dual: str,
    right_source: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    if basis in FORBIDDEN_BASIS:
        raise ValueError(f"禁止 basis: {basis}")
    left_source = str(bubble.get("source_record_id") or "")
    left_occ = str(bubble.get("occurrence_id") or "")
    right = right_source or page
    right_source_id = str(right.get("source_record_id") or page.get("source_record_id") or "")
    if not right_source_id.startswith("source-record:libredwg:"):
        handle = _token_handle(str(page.get("drawing_number") or "PAGE"))
        right_source_id = f"source-record:libredwg:{revision}:{handle}"
    right_occ = str(right.get("occurrence_id") or "")
    if not right_occ.startswith("occurrence:"):
        right_occ = f"occurrence:sheet/{str(page.get('drawing_number') or 'PAGE').upper()}"
    digest = hashlib.sha256(
        f"{left_source}|{left_occ}|{right_source_id}|{target_kind}|{basis}".encode("utf-8")
    ).hexdigest()[:16]
    link_id = f"index-crossref:{revision}:{digest}"
    evidence = _merge_refs(
        [
            bubble.get("evidence_refs") or (),
            (left_source, left_occ, right_source_id, right_occ),
        ]
    )
    status = (
        "has_target_page" if target_kind == "page" else "has_target_detail"
    )
    bubble_status = bubble.setdefault("_resolved_status", status)
    if bubble_status != status:
        bubble["_resolved_status"] = status
    return {
        "schema_id": LINK_SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "link_id": link_id,
        "edge_type": "bubble_to_detail",
        "dual": dual,
        "status": "bound",
        "basis": basis,
        "source_record_id": left_source,
        "occurrence_id": left_occ,
        "left": {
            "role": "index_bubble",
            "source_record_id": left_source,
            "occurrence_id": left_occ,
            "drawing_number": str(bubble.get("drawing_number") or ""),
            "mark": str(bubble.get("mark") or ""),
            "center": bubble.get("center") or bubble.get("center_local"),
        },
        "right": {
            "role": "target_page" if target_kind == "page" else "detail_region",
            "drawing_number": str(page.get("drawing_number") or "").upper(),
            "sequence": sequence,
            "source_record_id": right_source_id,
            "occurrence_id": right_occ,
            "title": page.get("title"),
        },
        "evidence_refs": evidence,
        "drawing_numbers": sorted(
            {
                str(bubble.get("drawing_number") or "").upper(),
                str(page.get("drawing_number") or "").upper(),
            }
            - {""}
        ),
        "producer": RULE_ID,
    }


def _slim_bubble(
    bubble: Mapping[str, Any],
    revision: str,
    index: int,
) -> dict[str, Any]:
    source = str(bubble.get("source_record_id") or "")
    occ = str(bubble.get("occurrence_id") or "")
    mark = str(bubble.get("mark") or "")
    status = str(bubble.get("_resolved_status") or "unresolved")
    return {
        "bubble_id": f"index-bubble:{revision}:{index:04d}",
        "source_record_id": source,
        "occurrence_id": occ,
        "drawing_number": str(bubble.get("drawing_number") or ""),
        "mark": mark,
        "center": bubble.get("center") or bubble.get("center_local"),
        "status": status,
        "same_as": bool(bubble.get("same_as") or _bubble_has_same_as(bubble)),
        "evidence_refs": list(bubble.get("evidence_refs") or ()),
    }


def _bubble_has_same_as(bubble: Mapping[str, Any]) -> bool:
    if bubble.get("same_as"):
        return True
    identity = bubble.get("identity") if isinstance(bubble.get("identity"), Mapping) else {}
    if identity.get("same_as"):
        return True
    blob = " ".join(
        str(item)
        for item in (
            identity.get("mark"),
            bubble.get("mark"),
            *(identity.get("evidence_refs") or ()),
        )
        if item
    )
    return any(marker in blob for marker in SAME_AS_MARKERS)


def _unique_same_page_detail(
    bubble: Mapping[str, Any],
    bubbles: Sequence[Mapping[str, Any]],
) -> Mapping[str, Any] | None:
    mark = str(bubble.get("mark") or "").strip()
    drawing = str(bubble.get("drawing_number") or "").strip().upper()
    self_key = _bubble_key(bubble)
    hits = []
    for item in bubbles:
        if _bubble_key(item) == self_key:
            continue
        if str(item.get("drawing_number") or "").strip().upper() != drawing:
            continue
        if str(item.get("mark") or "").strip() != mark:
            continue
        paper = _paper_diameter(item)
        if paper is None:
            continue
        if paper_circle_role(paper, on_axis_extension=False) != ROLE_DETAIL_SYMBOL:
            continue
        hits.append(item)
    if len(hits) == 1:
        return hits[0]
    return None


def _paper_diameter(item: Mapping[str, Any]) -> float | None:
    identity = item.get("identity") if isinstance(item.get("identity"), Mapping) else {}
    nested = identity.get("circle") if isinstance(identity.get("circle"), Mapping) else {}
    for value in (
        item.get("paper_diameter_mm"),
        nested.get("paper_diameter_mm"),
        (item.get("circle") or {}).get("paper_diameter_mm")
        if isinstance(item.get("circle"), Mapping)
        else None,
    ):
        try:
            if value is None or value == "":
                continue
            paper = float(value)
        except (TypeError, ValueError):
            continue
        if paper > 0:
            return paper
    return None


def _title_has_section(title: Any, mark: str) -> bool:
    text = str(title or "")
    found = SECTION_TITLE_RE.findall(text)
    return mark in found and found.count(mark) == 1


def _load_sheets(root: Path) -> list[dict[str, Any]]:
    path = root / "documents" / "documents.jsonl"
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if not text:
            continue
        row = json.loads(text)
        if row.get("object_type") != "Sheet":
            continue
        rows.append(row)
    return rows


def _collection_gate(root: Path) -> dict[str, Any]:
    path = root / "components" / "index_bubble" / "manifest.json"
    if not path.is_file():
        return {"source": "missing", "rejected": {}}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"source": "missing", "rejected": {}}
    gate = payload.get("collection_gate")
    return dict(gate) if isinstance(gate, Mapping) else {"source": payload.get("status"), "rejected": {}}


def _bubble_key(bubble: Mapping[str, Any]) -> str:
    return "|".join(
        (
            str(bubble.get("source_record_id") or ""),
            str(bubble.get("occurrence_id") or ""),
        )
    )


def _revision_key(root: Path, bubbles: Sequence[Mapping[str, Any]]) -> str:
    path = root / "presenter-view" / "manifest.json"
    if path.is_file():
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            payload = {}
        rev = str(payload.get("revision_key") or "")
        if re.fullmatch(r"[0-9a-f]+", rev):
            return rev
    for item in bubbles:
        cid = str(item.get("candidate_group_id") or "")
        parts = cid.split(":")
        if len(parts) >= 2 and re.fullmatch(r"[0-9a-f]+", parts[1]):
            return parts[1]
        source = str(item.get("source_record_id") or "")
        match = re.match(r"source-record:libredwg:([0-9a-f]+):", source)
        if match:
            return match.group(1)
    return "unknown"


def _token_handle(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:8].upper()


def _merge_refs(groups: Sequence[Sequence[Any]]) -> list[str]:
    found: list[str] = []
    for group in groups:
        for item in group:
            text = str(item or "").strip()
            if (
                text
                and text not in found
                and (
                    text.startswith("source-record:")
                    or text.startswith("occurrence:")
                    or text.startswith("cad:")
                )
            ):
                found.append(text)
    return found


def _dump(payload: Mapping[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


MANIFEST = {
    "id": "index_crossref",
    "title": "索引对账提取器",
    "discipline": "common",
    "grammar_layer": "gb_linework",
    "depends_on": ("index_bubble", "presenter_view", "documents"),
    "consumes": ("index_bubble", "presenter_view", "documents"),
    "emits": ("index_crossref",),
    "code_paths": ("cdm_ir/extractors/common/index_crossref.py",),
    "overlay": None,
    "in_default_pipeline": False,
    "frozen_if_discipline": (),
    "status": "embedded",
    "entry": "run_project_index_crossref",
    "description": "索引泡↔详图页/详图区；图号函数，禁止就近猜页。",
    "consumes_edge_types": ("bubble_to_detail",),
}
