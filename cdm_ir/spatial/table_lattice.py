"""Line-first table and 附注 lattices. Sheet millimetres. No layer names.

A table is short words sitting in an H+V grid. Equal-length H rules
without three V columns, confirmed by 附注/说明 head or enumerated
prose, are notes — same proof order as tables. A second notes path
proves a left-aligned column of 条列长句 when there is no 附注 head
and no H lattice; it is still a column grammar, not heat and not
就近文字. One underline under a title is neither. The axis grid is
not a table. Lengths (41 mm, 3×3, 6 行成栏) are 宜.

Callers check the sheet title first: 说明 / 清单 / 目录 in the
图名 skips this extractor. Other sheets run as usual.
"""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path
from typing import Mapping, Sequence

from cdm_ir.spatial.sheet_regions.geometry import (
    center,
    find_parent,
    intersection,
    median,
    point_in_box,
    rect_area,
    union,
    x_overlap_frac,
)

GEOM_DXF = frozenset({"LINE", "LWPOLYLINE", "POLYLINE"})
TEXT_DXF = frozenset({"TEXT", "MTEXT"})
THIN_MM = 2.0
MIN_RULE_MM = 8.0
MIN_H_RANKS = 3
MIN_V_RANKS = 3
MIN_SHORT = 4
MIN_NOTE_LINES = 2
NOTE_HEAD_GROW_MM = 6.0  # 宜：横格并集上沿挂「附注：」
PROSE_MIN_LINES = 6
PROSE_Y_GAP_MM = 20.0
PROSE_LEFT_ALIGN_MM = 28.0
PROSE_MIN_WIDTH_MM = 60.0
PROSE_MIN_HEIGHT_MM = 40.0
LEN_ABS = 3.0
LEN_REL = 0.15
X_OVERLAP = 0.40
INSERT_MAX_MM = 200.0
PAD_MM = 1.0
HANZI_RE = re.compile(r"[\u4e00-\u9fff]")
NOTE_HEAD_RE = re.compile(r"^\s*(附注|说明|注)[:：]?$")
NOTE_ENUM_RE = re.compile(r"^\s*(附注|说明|\d+[、．.])")
NOTE_SECTION_RE = re.compile(r"^\s*[一二三四五六七八九十]+、")
PROSE_RE = re.compile(r"[。；]")
SCALE_RE = re.compile(r"^\s*1\s*[:：]\s*\d+")
TITLE_SKIP_MARKERS = ("说明", "清单", "目录")


def skip_table_lattice(title: str) -> bool:
    """图名里有说明 / 清单 / 目录，本页不跑表格识别。"""

    compact = str(title or "")
    return any(marker in compact for marker in TITLE_SKIP_MARKERS)


def hanzi_count(text: str) -> int:
    return len(HANZI_RE.findall(text))


def compact_len(text: str) -> int:
    return len(re.sub(r"\s+", "", text))


def is_note_head(text: str) -> bool:
    return bool(NOTE_HEAD_RE.match(str(text or "").strip()))


def is_note_section(text: str) -> bool:
    """栏目标题：一、… 或短句以「说明」收尾。不是图名闸门。"""

    compact = str(text or "").strip()
    if not compact:
        return False
    if NOTE_SECTION_RE.match(compact):
        return True
    return compact.endswith("说明") and 2 <= hanzi_count(compact) <= 10


def is_note_body(text: str) -> bool:
    return is_note_text(text) or is_note_head(text) or is_note_section(text)


def is_note_text(text: str) -> bool:
    compact = text.strip()
    if not compact:
        return False
    n_hanzi = hanzi_count(compact)
    if NOTE_ENUM_RE.match(compact) and (n_hanzi >= 8 or compact_len(compact) >= 12):
        return True
    return bool(PROSE_RE.search(compact) and n_hanzi >= 8)


def is_short_cell(text: str) -> bool:
    compact = text.strip()
    if not compact or SCALE_RE.match(compact) or is_note_text(compact):
        return False
    return (hanzi_count(compact) or compact_len(compact)) <= 12


def is_sheet_furniture(box: Sequence[float], paper: Sequence[float]) -> bool:
    width = float(box[2]) - float(box[0])
    height = float(box[3]) - float(box[1])
    paper_w, paper_h = float(paper[0]), float(paper[1])
    return (
        width >= 0.55 * paper_w
        or height >= 0.55 * paper_h
        or width * height >= 0.18 * paper_w * paper_h
    )


def pad_stroke(box: Sequence[float], pad: float = PAD_MM) -> list[float]:
    """Give a zero-thickness CAD stroke a paper thickness so boxes can meet."""

    x0, y0, x1, y1 = (float(box[0]), float(box[1]), float(box[2]), float(box[3]))
    if x1 - x0 < 1e-6:
        x0, x1 = x0 - pad, x1 + pad
    if y1 - y0 < 1e-6:
        y0, y1 = y0 - pad, y1 + pad
    return [x0, y0, x1, y1]


def stroke_dir(box: Sequence[float]) -> tuple[str | None, float]:
    width = abs(float(box[2]) - float(box[0]))
    height = abs(float(box[3]) - float(box[1]))
    if height <= THIN_MM and width >= MIN_RULE_MM:
        return "H", width
    if width <= THIN_MM and height >= MIN_RULE_MM:
        return "V", height
    return None, 0.0


def _same_length(left: float, right: float) -> bool:
    return abs(left - right) <= max(LEN_ABS, LEN_REL * max(left, right))


def _union_boxes(boxes: Sequence[Sequence[float]]) -> list[float]:
    return [
        min(item[0] for item in boxes),
        min(item[1] for item in boxes),
        max(item[2] for item in boxes),
        max(item[3] for item in boxes),
    ]


def _ranks(values: Sequence[float], step: float = 1.0) -> list[float]:
    return sorted({round(float(value) / step) * step for value in values})


def _nearest_rank(value: float, ranks: Sequence[float]) -> int | None:
    if not ranks:
        return None
    best_i, best = 0, abs(float(value) - float(ranks[0]))
    for index, rank in enumerate(ranks):
        gap = abs(float(value) - float(rank))
        if gap < best:
            best, best_i = gap, index
    return best_i


def load_project_table_world_boxes(
    documents_dir: str | Path,
    table_extraction_dir: str | Path | None = None,
) -> dict[str, list[list[float]]]:
    """World-mm lattices from the table extractor, keyed by drawing number."""

    from cdm_ir.spatial.table_extractor import load_table_world_boxes

    if table_extraction_dir is not None:
        return load_table_world_boxes(table_extraction_dir)
    root = Path(documents_dir).expanduser().resolve()
    project = root.parent if root.name == "documents" else root
    return load_table_world_boxes(project / "components" / "table_extractor")


def tables_to_world(
    tables: Sequence[Mapping],
    frame: Sequence[float],
    paper: Sequence[float],
) -> list[list[float]]:
    from cdm_ir.primitives.coords import sheet_box_to_world

    boxes: list[list[float]] = []
    for table in tables:
        box = table.get("bbox") if isinstance(table, Mapping) else table
        if not box or len(box) < 4:
            continue
        world = sheet_box_to_world(box, frame, paper)
        if world[2] <= world[0] or world[3] <= world[1]:
            continue
        boxes.append([float(world[0]), float(world[1]), float(world[2]), float(world[3])])
    return boxes


def find_tables(
    entities: Sequence[Mapping],
    source_texts: Mapping[str, str],
    paper: Sequence[float],
    *,
    axis_box: Sequence[float] | None = None,
    title_sheet: Sequence[float] | None = None,
    content: Sequence[float] | None = None,
) -> list[dict]:
    """Prove tables from H+V rules, then attach short cells.

    Each table: sheet-mm bbox from the stroke union (plus a compact INSERT
    host), stroke handles, and cell texts. No schedule semantics.
    """

    hs, vs, inserts, texts = _collect(entities, source_texts, paper)
    groups = _cluster_h(hs)
    found: list[dict] = []
    for members in groups:
        table = _prove_table(
            [hs[i] for i in members],
            hs,
            vs,
            inserts,
            texts,
            paper,
            axis_box=axis_box,
            title_sheet=title_sheet,
            content=content,
            entities=entities,
        )
        if table is not None:
            found.append(table)
    found.extend(
        _insert_grids(
            inserts,
            texts,
            paper,
            axis_box=axis_box,
            title_sheet=title_sheet,
            content=content,
            entities=entities,
        )
    )
    return _dedup(found)


def find_notes(
    entities: Sequence[Mapping],
    source_texts: Mapping[str, str],
    paper: Sequence[float],
    *,
    axis_box: Sequence[float] | None = None,
    title_sheet: Sequence[float] | None = None,
    content: Sequence[float] | None = None,
) -> list[dict]:
    """Prove 附注 from equal-length H rules, then a left-aligned prose column.

    Same H clustering as tables. Rejected when three V ranks appear
    (that is a table). Confirmed by 附注/说明 head or enumerated prose
    sitting on the rules. If that lattice is absent, a tall left-aligned
    column of 条列长句 still proves notes. Not heat, not 就近文字.
    """

    hs, vs, _inserts, texts = _collect(entities, source_texts, paper)
    found: list[dict] = []
    for members in _cluster_h(hs):
        note = _prove_notes(
            [hs[i] for i in members],
            vs,
            texts,
            paper,
            axis_box=axis_box,
            title_sheet=title_sheet,
            content=content,
            entities=entities,
        )
        if note is not None:
            found.append(note)
    found.extend(
        _prove_note_columns(
            texts,
            paper,
            axis_box=axis_box,
            title_sheet=title_sheet,
            content=content,
            entities=entities,
        )
    )
    return _dedup(found)


def _collect(
    entities: Sequence[Mapping],
    source_texts: Mapping[str, str],
    paper: Sequence[float],
) -> tuple[list[dict], list[dict], list[dict], list[dict]]:
    hs: list[dict] = []
    vs: list[dict] = []
    inserts: list[dict] = []
    texts: list[dict] = []
    for entity in entities:
        raw = entity.get("bbox_sheet_mm")
        dxf = str(entity.get("dxf") or "")
        handle = str(entity.get("handle") or "")
        if not raw:
            continue
        box = [float(raw[0]), float(raw[1]), float(raw[2]), float(raw[3])]
        if dxf in TEXT_DXF:
            value = str(source_texts.get(handle, "")).strip()
            if value:
                texts.append({"handle": handle, "bbox": box, "text": value})
            continue
        if dxf == "INSERT":
            if not is_sheet_furniture(box, paper):
                inserts.append({"handle": handle, "bbox": box})
            continue
        if dxf not in GEOM_DXF or is_sheet_furniture(box, paper):
            continue
        kind, length = stroke_dir(box)
        item = {
            "handle": handle,
            "bbox": box,
            "padded": pad_stroke(box),
            "length": length,
            "parent": str(entity.get("parent_instance_id") or ""),
        }
        if kind == "H":
            hs.append(item)
        elif kind == "V":
            vs.append(item)
    return hs, vs, inserts, texts


def _cluster_h(hs: Sequence[Mapping]) -> list[list[int]]:
    if len(hs) < MIN_H_RANKS:
        return []
    parent = list(range(len(hs)))
    for i, left in enumerate(hs):
        for j, right in enumerate(hs):
            if j <= i:
                continue
            if not _same_length(left["length"], right["length"]):
                continue
            if x_overlap_frac(left["bbox"], right["bbox"]) < X_OVERLAP:
                continue
            gy = max(
                0.0,
                right["bbox"][1] - left["bbox"][3],
                left["bbox"][1] - right["bbox"][3],
            )
            link = max(14.0, 0.45 * max(left["length"], right["length"]))
            if gy <= link:
                union(parent, i, j)
    buckets: dict[int, list[int]] = defaultdict(list)
    for index in range(len(hs)):
        buckets[find_parent(parent, index)].append(index)
    return [members for members in buckets.values() if len(members) >= MIN_H_RANKS]


def _prove_table(
    h_strokes: Sequence[Mapping],
    all_hs: Sequence[Mapping],
    vs: Sequence[Mapping],
    inserts: Sequence[Mapping],
    texts: Sequence[Mapping],
    paper: Sequence[float],
    *,
    axis_box: Sequence[float] | None,
    title_sheet: Sequence[float] | None,
    content: Sequence[float] | None,
    entities: Sequence[Mapping],
) -> dict | None:
    h_box = _union_boxes([item["padded"] for item in h_strokes])
    v_hits = [
        item
        for item in vs
        if intersection(item["padded"], h_box) is not None
        and item["length"] <= 0.55 * float(paper[1])
    ]
    y_ranks = _ranks(0.5 * (item["bbox"][1] + item["bbox"][3]) for item in h_strokes)
    x_ranks = _ranks(0.5 * (item["bbox"][0] + item["bbox"][2]) for item in v_hits)
    if len(y_ranks) < MIN_H_RANKS or len(x_ranks) < MIN_V_RANKS:
        return None
    box = _union_boxes(
        [item["padded"] for item in h_strokes] + [item["padded"] for item in v_hits]
    )
    host = _host_insert(box, inserts)
    if host is not None:
        box = _union_boxes([box, host["bbox"]])
    if is_sheet_furniture(box, paper):
        return None
    if title_sheet is not None and point_in_box(center(box), title_sheet):
        return None
    if content is not None and not point_in_box(center(box), content):
        return None
    if axis_box is not None and point_in_box(center(box), axis_box):
        return None
    if _has_drawing(box, entities, paper):
        return None
    inside = [item for item in texts if point_in_box(center(item["bbox"]), box)]
    notes = [item for item in inside if is_note_text(item["text"])]
    short = [item for item in inside if is_short_cell(item["text"])]
    if len(short) < MIN_SHORT:
        return None
    if len(notes) > len(short):
        return None
    extra_h = [
        item
        for item in all_hs
        if intersection(item["padded"], box) is not None
    ]
    extra_v = [
        item
        for item in vs
        if intersection(item["padded"], box) is not None
        and item["length"] <= 0.55 * float(paper[1])
    ]
    strokes = list(
        dict.fromkeys(
            [*(item["handle"] for item in extra_h if item["handle"]),
             *(item["handle"] for item in extra_v if item["handle"]),
             *( [host["handle"]] if host and host.get("handle") else [] )]
        )
    )
    cells = []
    for item in inside:
        if is_note_text(item["text"]):
            continue
        cx, cy = center(item["bbox"])
        cells.append(
            {
                "handle": item["handle"],
                "text": item["text"],
                "bbox": [round(value, 1) for value in item["bbox"]],
                "row": _nearest_rank(cy, y_ranks),
                "col": _nearest_rank(cx, x_ranks),
            }
        )
    return {
        "bbox": [round(value, 1) for value in box],
        "kind": "table",
        "strokes": strokes,
        "cells": cells,
        "row_count": len(y_ranks),
        "col_count": len(x_ranks),
        "evidence_refs": list(
            dict.fromkeys(
                [*(item["handle"] for item in cells if item["handle"]), *strokes]
            )
        ),
    }


def _prove_notes(
    h_strokes: Sequence[Mapping],
    vs: Sequence[Mapping],
    texts: Sequence[Mapping],
    paper: Sequence[float],
    *,
    axis_box: Sequence[float] | None,
    title_sheet: Sequence[float] | None,
    content: Sequence[float] | None,
    entities: Sequence[Mapping],
) -> dict | None:
    h_box = _union_boxes([item["padded"] for item in h_strokes])
    v_hits = [
        item
        for item in vs
        if intersection(item["padded"], h_box) is not None
        and item["length"] <= 0.55 * float(paper[1])
    ]
    y_ranks = _ranks(0.5 * (item["bbox"][1] + item["bbox"][3]) for item in h_strokes)
    x_ranks = _ranks(0.5 * (item["bbox"][0] + item["bbox"][2]) for item in v_hits)
    if len(y_ranks) < MIN_H_RANKS or len(x_ranks) >= MIN_V_RANKS:
        return None
    search = [
        h_box[0],
        h_box[1] - NOTE_HEAD_GROW_MM,
        h_box[2],
        h_box[3] + NOTE_HEAD_GROW_MM,
    ]
    inside = [item for item in texts if point_in_box(center(item["bbox"]), search)]
    notes = [item for item in inside if is_note_text(item["text"])]
    heads = [item for item in inside if is_note_head(item["text"])]
    short = [item for item in inside if is_short_cell(item["text"])]
    if len(notes) < MIN_NOTE_LINES:
        return None
    if len(short) >= len(notes):
        return None
    if not heads and len(notes) < 3:
        return None
    box = _union_boxes([h_box] + [item["bbox"] for item in notes + heads])
    if is_sheet_furniture(box, paper):
        return None
    if title_sheet is not None and point_in_box(center(box), title_sheet):
        return None
    if content is not None and not point_in_box(center(box), content):
        return None
    if axis_box is not None and point_in_box(center(box), axis_box):
        return None
    if _has_drawing(box, entities, paper):
        return None
    strokes = list(
        dict.fromkeys(item["handle"] for item in h_strokes if item.get("handle"))
    )
    lines = []
    for item in heads + notes:
        cx, cy = center(item["bbox"])
        lines.append(
            {
                "handle": item["handle"],
                "text": item["text"],
                "bbox": [round(value, 1) for value in item["bbox"]],
                "row": _nearest_rank(cy, y_ranks),
                "col": 0,
            }
        )
    return {
        "bbox": [round(value, 1) for value in box],
        "kind": "notes",
        "strokes": strokes,
        "cells": lines,
        "row_count": len(y_ranks),
        "col_count": 1,
        "evidence_refs": list(
            dict.fromkeys(
                [*(item["handle"] for item in lines if item["handle"]), *strokes]
            )
        ),
    }


def _in_reading_domain(
    box: Sequence[float],
    *,
    axis_box: Sequence[float] | None,
    title_sheet: Sequence[float] | None,
    content: Sequence[float] | None,
) -> bool:
    xy = center(box)
    if title_sheet is not None and point_in_box(xy, title_sheet):
        return False
    if content is not None and not point_in_box(xy, content):
        return False
    if axis_box is not None and point_in_box(xy, axis_box):
        return False
    return True


def _cluster_note_column(seeds: Sequence[Mapping]) -> list[list[Mapping]]:
    if len(seeds) < PROSE_MIN_LINES:
        return []
    parent = list(range(len(seeds)))
    for i, left in enumerate(seeds):
        for j, right in enumerate(seeds):
            if j <= i:
                continue
            if abs(float(left["bbox"][0]) - float(right["bbox"][0])) > PROSE_LEFT_ALIGN_MM:
                continue
            gy = max(
                0.0,
                right["bbox"][1] - left["bbox"][3],
                left["bbox"][1] - right["bbox"][3],
            )
            if gy <= PROSE_Y_GAP_MM:
                union(parent, i, j)
    buckets: dict[int, list[Mapping]] = defaultdict(list)
    for index, item in enumerate(seeds):
        buckets[find_parent(parent, index)].append(item)
    return [members for members in buckets.values() if len(members) >= PROSE_MIN_LINES]


def _prove_note_columns(
    texts: Sequence[Mapping],
    paper: Sequence[float],
    *,
    axis_box: Sequence[float] | None,
    title_sheet: Sequence[float] | None,
    content: Sequence[float] | None,
    entities: Sequence[Mapping],
) -> list[dict]:
    """Left-aligned 条列长句成栏. Used when the H-rule lattice is missing."""

    seeds = [
        item
        for item in texts
        if is_note_body(item["text"])
        and _in_reading_domain(
            item["bbox"],
            axis_box=axis_box,
            title_sheet=title_sheet,
            content=content,
        )
    ]
    found: list[dict] = []
    for members in _cluster_note_column(seeds):
        box = _union_boxes([item["bbox"] for item in members])
        if box[2] - box[0] < PROSE_MIN_WIDTH_MM or box[3] - box[1] < PROSE_MIN_HEIGHT_MM:
            continue
        if (box[2] - box[0]) >= 0.55 * float(paper[0]) or rect_area(box) >= 0.35 * float(
            paper[0]
        ) * float(paper[1]):
            continue
        if not _in_reading_domain(
            box, axis_box=axis_box, title_sheet=title_sheet, content=content
        ):
            continue
        if _has_drawing(box, entities, paper):
            continue
        inside = [item for item in texts if point_in_box(center(item["bbox"]), box)]
        bodies = [item for item in inside if is_note_body(item["text"])]
        short = [
            item
            for item in inside
            if is_short_cell(item["text"]) and not is_note_body(item["text"])
        ]
        if len(bodies) < PROSE_MIN_LINES or len(short) >= len(bodies):
            continue
        y_ranks = _ranks(0.5 * (item["bbox"][1] + item["bbox"][3]) for item in bodies)
        lines = []
        for item in bodies:
            cx, cy = center(item["bbox"])
            lines.append(
                {
                    "handle": item["handle"],
                    "text": item["text"],
                    "bbox": [round(value, 1) for value in item["bbox"]],
                    "row": _nearest_rank(cy, y_ranks),
                    "col": 0,
                }
            )
        found.append(
            {
                "bbox": [round(value, 1) for value in box],
                "kind": "notes",
                "strokes": [],
                "cells": lines,
                "row_count": len(y_ranks),
                "col_count": 1,
                "evidence_refs": list(
                    dict.fromkeys(item["handle"] for item in lines if item["handle"])
                ),
            }
        )
    return found


def _looks_short_grid(boxes: Sequence[Sequence[float]]) -> bool:
    if len(boxes) < 8:
        return False
    xs = _ranks((center(box)[0] for box in boxes), step=4.0)
    ys = _ranks((center(box)[1] for box in boxes), step=4.0)
    if len(xs) < 3 or len(ys) < 3:
        return False
    return len(boxes) / (len(xs) * len(ys)) >= 0.25


def _insert_grids(
    inserts: Sequence[Mapping],
    texts: Sequence[Mapping],
    paper: Sequence[float],
    *,
    axis_box: Sequence[float] | None,
    title_sheet: Sequence[float] | None,
    content: Sequence[float] | None,
    entities: Sequence[Mapping],
) -> list[dict]:
    """Block-hosted table: short cells on ranks, rules still inside the INSERT."""

    out: list[dict] = []
    for host in inserts:
        box = list(host["bbox"])
        width, height = box[2] - box[0], box[3] - box[1]
        if max(width, height) > INSERT_MAX_MM or min(width, height) < 16.0:
            continue
        if is_sheet_furniture(box, paper):
            continue
        if title_sheet is not None and point_in_box(center(box), title_sheet):
            continue
        if content is not None and not point_in_box(center(box), content):
            continue
        if axis_box is not None and point_in_box(center(box), axis_box):
            continue
        if _has_drawing(box, entities, paper):
            continue
        inside = [item for item in texts if point_in_box(center(item["bbox"]), box)]
        short = [item for item in inside if is_short_cell(item["text"])]
        notes = [item for item in inside if is_note_text(item["text"])]
        if len(short) < 8 or len(notes) > len(short):
            continue
        if not _looks_short_grid([item["bbox"] for item in short]):
            continue
        xs = _ranks((center(item["bbox"])[0] for item in short), step=4.0)
        ys = _ranks((center(item["bbox"])[1] for item in short), step=4.0)
        cells = []
        for item in inside:
            if is_note_text(item["text"]):
                continue
            cx, cy = center(item["bbox"])
            cells.append(
                {
                    "handle": item["handle"],
                    "text": item["text"],
                    "bbox": [round(value, 1) for value in item["bbox"]],
                    "row": _nearest_rank(cy, ys),
                    "col": _nearest_rank(cx, xs),
                }
            )
        out.append(
            {
                "bbox": [round(value, 1) for value in box],
                "kind": "table",
                "strokes": [host["handle"]] if host.get("handle") else [],
                "cells": cells,
                "row_count": len(ys),
                "col_count": len(xs),
                "evidence_refs": list(
                    dict.fromkeys(
                        [*(item["handle"] for item in cells if item["handle"]),
                         *([host["handle"]] if host.get("handle") else [])]
                    )
                ),
            }
        )
    return out


def _host_insert(box: Sequence[float], inserts: Sequence[Mapping]) -> dict | None:
    best = None
    best_cover = 0.0
    for item in inserts:
        host = item["bbox"]
        width, height = host[2] - host[0], host[3] - host[1]
        if max(width, height) > INSERT_MAX_MM or min(width, height) < 12.0:
            continue
        hit = intersection(box, host)
        if hit is None:
            continue
        cover = rect_area(hit) / max(rect_area(box), 1e-6)
        contain = rect_area(hit) / max(rect_area(host), 1e-6)
        score = max(cover, contain)
        if score >= 0.40 and score > best_cover:
            best = item
            best_cover = score
    return best


def _has_drawing(
    box: Sequence[float],
    entities: Sequence[Mapping],
    paper: Sequence[float],
) -> bool:
    for entity in entities:
        raw = entity.get("bbox_sheet_mm")
        dxf = str(entity.get("dxf") or "")
        if not raw or is_sheet_furniture(raw, paper):
            continue
        if intersection(pad_stroke(raw), box) is None:
            continue
        if dxf == "HATCH" or dxf.startswith("DIM"):
            return True
    return False


def _dedup(tables: Sequence[Mapping]) -> list[dict]:
    kept: list[dict] = []
    def _rank(row: Mapping) -> tuple[int, int, float]:
        return (
            1 if row.get("strokes") else 0,
            len(row.get("cells") or []),
            rect_area(row.get("bbox") or [0, 0, 0, 0]),
        )

    for item in sorted(tables, key=_rank, reverse=True):
        if any(_overlap(item["bbox"], other["bbox"]) >= 0.55 for other in kept):
            continue
        kept.append(dict(item))
    kept.sort(key=lambda row: (row["bbox"][1], row["bbox"][0]))
    return kept


def _overlap(a: Sequence[float], b: Sequence[float]) -> float:
    hit = intersection(a, b)
    if hit is None:
        return 0.0
    return rect_area(hit) / max(min(rect_area(a), rect_area(b)), 1e-6)
