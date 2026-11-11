"""Plan image transcription (``plan.image_transcribe``; docs/llm-assisted-tools-architecture.md U1, §3.5, WP1-1).

One request reads one embedded picture of a construction plan and writes down what is
on it: a table cell by cell (``rows``), any other text block by block (``free_text``),
nothing for photos and logos. No text can confirm what a picture says, so every
transcript is an ``unverifiable_transcription`` item: ``plan.read`` and ``plan.search``
show it as "图片转写·待核对", never as plan text and never as checked. The model sees
only the picture and a short alias; nothing of the plan's text goes with it, so it has
nothing to complete the picture from.

``verify`` checks the shape only (cells are strings, ``uncertain`` names cells and lines
that exist) and drops the text of photos and logos; it cannot check content. A picture with
text is read twice, the second time as a request of its own: ``cross_checked`` adds to
``uncertain`` every cell and line the two reads do not give alike and what the second read
doubted itself, and all of them when the reads mostly differ or read the table in another
shape. Agreeing reads are not checked either: the same misreading twice stands.

The capability layer finds this module by its name (``assist_tasks.py``) and calls
``register(registry)``. The task has no ``scope``: ``assist.resolve`` and the shared
prewarm do not run it; ``plan.read_images`` and the plan image prewarm do.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Mapping, Sequence
from difflib import SequenceMatcher
from typing import Any

from cdm_ir.llm.assist.contract import (
    AssistAnswerRejected,
    AssistCandidates,
    AssistItemResult,
    ExpectedItem,
    SchemaTask,
)

from .image_transcripts import TRANSCRIBE_TASK_ID, TRANSCRIPT_LABEL, TRANSCRIPT_ORIGIN
from .images import IMAGE_REF_PREFIX


TASK_ID = TRANSCRIBE_TASK_ID
PROMPT_VERSION = "pit-2"
THINKING = "max"
# Two reads that give alike fewer than this share of the cells and lines either wrote leave
# the whole transcript uncertain (WP1-1 review M4: site plans' small text).
MIN_AGREEMENT = 0.8
# The rules ``cross_checked`` compares two reads by; a transcript compared by other rules is
# compared again (both reads come from the runner's cache).
CHECK_VERSION = "xc-3"
IMAGE_ALIAS = "i1"
IMAGE_KINDS = ("table", "drawing", "photo", "logo", "other")
TEXTLESS_KINDS = frozenset({"photo", "logo"})
MAX_ROWS = 150
MAX_COLUMNS = 24
MAX_CELL_CHARS = 300
MAX_LINES = 200
MAX_LINE_CHARS = 400
_UNCERTAIN_RE = re.compile(r"^(?:r([1-9][0-9]{0,2})c([1-9][0-9]{0,1})|t([1-9][0-9]{0,2}))$")
_BLANKS_RE = re.compile(r"[ \t\u3000]+")
# Comparison keys keep every mark that can change what a cell says (± % @ # / ~ ≥ …); only
# separators and blanks are dropped, and these marks count only in the place they mean something.
_MINUS = frozenset("-\u2010\u2011\u2012\u2013\u2014\u2015\u2212\ufe58\ufe63")  # next to a digit
_NUMBER_MARKS = frozenset(".:")  # between two digits
_COMPARISONS = frozenset("<>")  # before a digit, "=", "." or a minus; else book-title marks
_SEPARATORS = frozenset(
    ",;!?'\"()[]{}_"
    "、。，；：！？…‥·•‧"
    "‘’“”「」『』《》〈〉【】〔〕〖〗"
)
# What separators and blanks stand between two digits as, however written: "1、2号楼" is not
# "12号楼", nor "Φ8@100(2)" "Φ8@1002".
_DIGIT_GAP = ","

INSTRUCTIONS = (
    "附图 i1 是一份施工方案（Word 文档）里嵌入的一张图片。按图片上实际看得到的内容逐字转写；"
    "不要推断、补全、纠正、换算或总结任何内容。你的转写会标注“图片转写·待核对”，由人工对照原图核对。"
)
RULES = (
    "kind：table=表格（有格线或明显按行列排列）；drawing=图纸、平面布置图、示意图、流程图、"
    "组织结构图；photo=照片、效果图；logo=标志、印章、公司名牌等装饰图；other=其他。",
    "table：rows 按图上从上到下的行、每行从左到右的格逐格转写，一行一个数组，各行格数相同，"
    "按表格最细的列划分计格。合并单元格的文字只写在它左上角那一格，被它覆盖的其余格写空字符串；"
    "空白格、画斜线的格也写空字符串。表格外的标题和表下的注释写进 free_text。",
    "drawing、other：rows 写空数组；图上看得清的文字从上到下、从左到右逐条写进 free_text，"
    "一个文字块（一行字或一个框里的字）一条；看不清的小字不写。",
    "photo、logo：rows 和 free_text 都写空数组，不转写照片和标志里的字。",
    "逐字照抄：数字、单位、强度等级、抗渗等级、标高、符号（±、Φ、≥、%）、标点和书名号都照原样写，"
    "不改写成规范写法，不合并、不拆分、不增删条目，不写图上没有的字。一个格子里分几行写的字，"
    "按原来的顺序连起来写在同一格里。",
    "有字但看不清或没有把握的格子和条目（字小、字迹重叠、压线或残缺的都算）：照样写出你读到的部分，"
    "不要按常见说法猜补（一个字也读不出就写空字符串），"
    "并把位置写进 uncertain：格子写 r行号c列号（从 1 起，如 r3c2），free_text 的条目写 t序号（从 1 起，如 t4）。",
    "整张图大部分文字读不出时 illegible 写 true，只写能确定的部分；否则写 false。",
)
ANSWER_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["task", "kind", "rows", "free_text", "illegible", "uncertain"],
    "properties": {
        "task": {"const": TASK_ID},
        "kind": {"enum": list(IMAGE_KINDS)},
        "rows": {
            "type": "array",
            "maxItems": MAX_ROWS,
            "items": {
                "type": "array",
                "maxItems": MAX_COLUMNS,
                "items": {"type": "string", "maxLength": MAX_CELL_CHARS},
            },
        },
        "free_text": {
            "type": "array",
            "maxItems": MAX_LINES,
            "items": {"type": "string", "maxLength": MAX_LINE_CHARS},
        },
        "illegible": {"type": "boolean"},
        "uncertain": {
            "type": "array",
            "maxItems": MAX_ROWS * MAX_COLUMNS,
            "items": {"type": "string", "pattern": _UNCERTAIN_RE.pattern},
        },
    },
}
# Placeholders, not plan words: an example value must never read as an answer.
ANSWER_EXAMPLE: Mapping[str, Any] = {
    "task": TASK_ID,
    "kind": "table",
    "rows": [["〈表头1〉", "〈表头2〉", "〈表头3〉"], ["〈第2行第1格〉", "", "〈第2行第3格〉"]],
    "free_text": ["〈表下注释〉"],
    "illegible": False,
    "uncertain": ["r2c3"],
}


class PlanImageTranscribeTask(SchemaTask):
    task_id = TASK_ID
    task_label = "方案图片转写"
    prompt_version = PROMPT_VERSION
    instructions = INSTRUCTIONS
    rules = RULES
    answer_schema = ANSWER_SCHEMA
    answer_example = ANSWER_EXAMPLE
    enabled_by_default = False
    thinking = THINKING
    check_version = CHECK_VERSION

    def __init__(self, *, thinking: str = THINKING) -> None:
        self.thinking = thinking

    def expected_items(self, candidates: Any) -> Sequence[ExpectedItem]:
        sha = _context(candidates, "sha256")
        return (ExpectedItem(IMAGE_ALIAS, subject_ref=IMAGE_REF_PREFIX + sha, fingerprint=_fingerprint(sha)),)

    def verify(self, answer: Mapping[str, Any], candidates: Any) -> Sequence[AssistItemResult]:
        sha = _context(candidates, "sha256")
        ref = IMAGE_REF_PREFIX + sha
        payload, flags = transcript_payload(answer)
        return (
            AssistItemResult.unverifiable(
                IMAGE_ALIAS,
                payload,
                (ref,),
                checks=("transcript_shape",),
                subject_ref=ref,
                fingerprint=_fingerprint(sha),
                flags=flags,
            ),
        )


def transcription_candidates(sha256: str, *, read: int = 1) -> AssistCandidates:
    """The candidates of one picture: the model sees its alias only, and from the second
    read on the read's number (a request of its own, never the first one's cached answer)."""

    view: dict[str, Any] = {"image_id": IMAGE_ALIAS}
    if read > 1:
        view["read"] = read
    return AssistCandidates(
        view=view,
        refs={IMAGE_ALIAS: IMAGE_REF_PREFIX + sha256},
        context={"sha256": sha256},
    )


def needs_second_read(payload: Mapping[str, Any]) -> bool:
    """Whether a transcript has any text to compare with a second read."""

    return bool(_written(payload))


def cross_checked(
    first: Mapping[str, Any], second: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """``first`` (a ``transcript_payload``) with what a second read leaves in doubt added to
    ``uncertain``, and the comparison ``{"reads", "places", "agreed", "all_uncertain",
    "rule"}`` (``"shapes_differ": true`` when the tables do).

    A cell or line agrees when the second read gives the same text, width, case, blanks and
    separators aside (``_key``: signs, ``%``, ``@``, ``#``, ``±`` and what stands between two
    digits count: -0.050 is not 0.050, 7.750 is not 7750, 1、2 is not 12). Tables are
    compared cell by cell once trailing empty rows and columns are cut; tables as wide but
    with rows one read has and the other not are lined up row by row first (``_lined_up``);
    tables of another width, or a table against none, agree nowhere and leave every place
    uncertain. Lines are compared as a multiset. In doubt: the places that do not agree, the
    cells only the second read wrote, what the second read put in its own ``uncertain``, and
    the row just below rows only one read has; every place when the reads agree on fewer
    than ``MIN_AGREEMENT`` of the places either wrote. ``illegible`` when either read says so.
    """

    rows, others = _trimmed(first.get("rows")), _trimmed(second.get("rows"))
    tables = bool(rows or others)
    same = bool(rows) and len(rows) == len(others) and len(rows[0]) == len(others[0])
    lined = _lined_up(rows, others)
    pairs, below = lined if lined is not None else ([], set())
    compared = [(r, rows[r], others[o]) for r, o in pairs]
    agreed = {
        cell_ref(r + 1, c)
        for r, row, other in compared
        for c, (cell, read) in enumerate(zip(row, other), start=1)
        if _key(cell) and _key(cell) == _key(read)
    }
    pool = Counter(key for key in map(_key, second.get("free_text") or ()) if key)
    for place, key in _written({"free_text": first.get("free_text")}):
        if pool[key] > 0:
            pool[key] -= 1
            agreed.add(place)
    written = _written(first)
    places = max(len(written), len(_written(second)))
    whole = lined is None or (places > 0 and len(agreed) < MIN_AGREEMENT * places)
    doubtful = {place for place, _key_text in written if whole or place not in agreed}
    doubtful |= {
        cell_ref(r + 1, c)
        for r, row, other in compared
        for c, (cell, read) in enumerate(zip(row, other), start=1)
        if not _key(cell) and _key(read)
    }
    doubtful |= {cell_ref(r + 1, c) for r in below for c, cell in enumerate(rows[r], start=1) if _key(cell)}
    doubtful |= _cells_doubted(first, second, pairs, same)
    doubtful |= _lines_doubted(first, second)
    uncertain = sorted(set(first.get("uncertain") or ()) | doubtful, key=_place_order)
    check: dict[str, Any] = {
        "reads": 2, "places": places, "agreed": len(agreed), "all_uncertain": whole, "rule": CHECK_VERSION,
    }
    if tables and not same:
        check["shapes_differ"] = True
    illegible = bool(first.get("illegible") or second.get("illegible"))
    return {**first, "illegible": illegible, "uncertain": uncertain}, check


def transcript_payload(answer: Mapping[str, Any]) -> tuple[dict[str, Any], tuple[str, ...]]:
    """The stored transcript of a schema-valid answer, and what was changed on the way.

    Rows are padded to one width; blanks inside a cell fold to one space (line breaks
    stay); photos and logos keep no text; ``uncertain`` keeps the cells and lines that
    exist, in table order.
    """

    kind = str(answer.get("kind") or "other")
    if kind not in IMAGE_KINDS:
        raise AssistAnswerRejected("schema_mismatch", f"unknown image kind {kind!r}")
    rows = [[_clean(cell) for cell in row] for row in answer.get("rows") or ()]
    lines = [_clean(line) for line in answer.get("free_text") or ()]
    flags: list[str] = []
    if kind in TEXTLESS_KINDS and (any(any(row) for row in rows) or any(lines)):
        flags.append("text_dropped")
    if kind in TEXTLESS_KINDS:
        rows, lines = [], []
    width = max((len(row) for row in rows), default=0)
    if any(len(row) != width for row in rows):
        flags.append("rows_padded")
        rows = [row + [""] * (width - len(row)) for row in rows]
    uncertain: list[str] = []
    for ref in answer.get("uncertain") or ():
        match = _UNCERTAIN_RE.match(str(ref))
        if match is None or ref in uncertain:
            continue
        if match.group(3) is not None:
            known = int(match.group(3)) <= len(lines)
        else:
            known = int(match.group(1)) <= len(rows) and int(match.group(2)) <= width
        if known:
            uncertain.append(str(ref))
        elif "uncertain_unknown_place" not in flags:
            flags.append("uncertain_unknown_place")
    uncertain.sort(key=_place_order)
    payload = {
        "image_kind": kind,
        "rows": rows,
        "free_text": lines,
        "illegible": bool(answer.get("illegible")),
        "uncertain": uncertain,
    }
    return payload, tuple(flags)


def cell_ref(row: int, column: int) -> str:
    """``uncertain`` name of a cell, 1-based."""

    return f"r{row}c{column}"


def line_ref(line: int) -> str:
    """``uncertain`` name of a ``free_text`` line, 1-based."""

    return f"t{line}"


def register(registry: Any, *, enabled_by_default: bool = False, replace: bool = False) -> Any:
    """Register ``plan.image_transcribe`` (vision, no scope: run by ``plan.read_images``)."""

    return registry.register(
        PlanImageTranscribeTask(),
        enabled_by_default=enabled_by_default,
        vision=True,
        description="方案里嵌入的图片 → 逐格、逐条转写（图片转写·待核对，不作校验）",
        replace=replace,
    )


def _context(candidates: Any, key: str) -> str:
    context = getattr(candidates, "context", None)
    value = context.get(key) if isinstance(context, Mapping) else None
    if not isinstance(value, str) or not value:
        raise AssistAnswerRejected("schema_mismatch", f"candidates carry no {key}")
    return value


def _fingerprint(sha256: str) -> str:
    return "sha256:" + sha256


def _clean(text: Any) -> str:
    lines = str(text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return "\n".join(part for part in (_BLANKS_RE.sub(" ", line).strip() for line in lines) if part)


def _place_order(ref: str) -> tuple[int, int, int]:
    match = _UNCERTAIN_RE.match(ref)
    assert match is not None
    if match.group(3) is not None:
        return (1, int(match.group(3)), 0)
    return (0, int(match.group(1)), int(match.group(2)))


def _written(payload: Mapping[str, Any]) -> list[tuple[str, str]]:
    """(place, comparison key) of every cell and line with text."""

    places = [
        (cell_ref(r, c), _key(cell))
        for r, row in enumerate(payload.get("rows") or (), start=1)
        for c, cell in enumerate(row, start=1)
    ]
    places += [(line_ref(t), _key(line)) for t, line in enumerate(payload.get("free_text") or (), start=1)]
    return [(place, key) for place, key in places if key]


def _trimmed(rows: Any) -> list[list[str]]:
    """``rows`` without trailing rows and columns that hold no text, one width."""

    table = [[str(cell) for cell in row] for row in rows or ()]
    while table and not any(_key(cell) for cell in table[-1]):
        table.pop()
    width = max((len(row) for row in table), default=0)
    while width and not any(len(row) >= width and _key(row[width - 1]) for row in table):
        width -= 1
    return [(row + [""] * width)[:width] for row in table]


def _cells(rows: Any) -> set[str]:
    return {cell_ref(r, c) for r, row in enumerate(rows, start=1) for c in range(1, len(row) + 1)}


def _lined_up(rows: list[list[str]], others: list[list[str]]) -> tuple[list[tuple[int, int]], set[int]] | None:
    """The (first, second) read rows compared cell by cell, 0-based, and the first read's
    rows just below rows only one read has, whose cells merged from above may differ.

    Tables of one shape pair row for row. Tables as wide whose rows differ in number (a note
    under the table in one read and in the text in the other) are lined up in order: rows
    alike in every cell pair, and a run of rows unlike in each read pairs row for row when
    the runs are as long. None when the tables are not as wide or one read has none: a
    column added or dropped shifts every cell, so no row can be paired.
    """

    if not rows and not others:
        return [], set()
    if not rows or not others or len(rows[0]) != len(others[0]):
        return None
    if len(rows) == len(others):
        return [(r, r) for r in range(len(rows))], set()
    keys = [tuple(map(_key, row)) for row in rows]
    other_keys = [tuple(map(_key, row)) for row in others]
    pairs: list[tuple[int, int]] = []
    below: set[int] = set()
    for tag, start, end, other_start, other_end in SequenceMatcher(None, keys, other_keys, autojunk=False).get_opcodes():
        if tag == "equal" or (tag == "replace" and end - start == other_end - other_start):
            pairs.extend(zip(range(start, end), range(other_start, other_end)))
        elif end < len(rows):
            below.add(end)
    return pairs, below


def _cells_doubted(
    first: Mapping[str, Any], second: Mapping[str, Any], pairs: list[tuple[int, int]], same: bool,
) -> set[str]:
    """The first read's cells the second read put in ``uncertain``: the same cell when the
    tables are of one shape, else that cell of the row it is lined up with."""

    cells = _cells(first.get("rows") or ())
    row_of = {other + 1: row + 1 for row, other in pairs}
    doubted: set[str] = set()
    for place in second.get("uncertain") or ():
        match = _UNCERTAIN_RE.match(str(place))
        if match is None or match.group(1) is None:
            continue
        row = int(match.group(1)) if same else row_of.get(int(match.group(1)))
        if row is not None and cell_ref(row, int(match.group(2))) in cells:
            doubted.add(cell_ref(row, int(match.group(2))))
    return doubted


def _lines_doubted(first: Mapping[str, Any], second: Mapping[str, Any]) -> set[str]:
    """The first read's lines that say what a line the second read put in ``uncertain`` says."""

    spots: dict[str, list[str]] = {}
    for place, key in _written({"free_text": first.get("free_text")}):
        spots.setdefault(key, []).append(place)
    lines = list(second.get("free_text") or ())
    doubted: set[str] = set()
    for place in second.get("uncertain") or ():
        match = _UNCERTAIN_RE.match(str(place))
        if match is None or match.group(3) is None or int(match.group(3)) > len(lines):
            continue
        found = spots.get(_key(lines[int(match.group(3)) - 1]))
        if found:
            doubted.add(found.pop(0))
    return doubted


def _key(text: Any) -> str:
    """``text`` as two reads are compared: NFKC, case folded; minus signs (any dash) next to
    a digit, ``.:`` between digits and ``<>`` before a number kept; blanks and separators
    dropped, save that any run of them between two digits is one ``_DIGIT_GAP``; every other
    mark kept as is. A mark's neighbours are taken with blanks left out."""

    chars = unicodedata.normalize("NFKC", str(text or "")).casefold()
    solid = [char for char in chars if not char.isspace()]
    kept: list[str] = []
    gap = False
    place = 0
    for char in chars:
        if char.isspace():
            gap = True
            continue
        before = solid[place - 1] if place else ""
        after = solid[place + 1] if place + 1 < len(solid) else ""
        place += 1
        mark = _mark(char, before, after)
        if not mark:
            gap = True
            continue
        if gap and kept and kept[-1].isdigit() and mark.isdigit():
            kept.append(_DIGIT_GAP)
        kept.append(mark)
        gap = False
    return "".join(kept)


def _mark(char: str, before: str, after: str) -> str:
    """What ``char`` leaves in a comparison key ("" for nothing), by its neighbours."""

    if char in _MINUS:
        return "-" if before.isdigit() or after.isdigit() else ""
    if char in _NUMBER_MARKS:
        return char if before.isdigit() and after.isdigit() else ""
    if char in _COMPARISONS:
        return char if after.isdigit() or after in ("=", ".") or after in _MINUS else ""
    return "" if char in _SEPARATORS else char


__all__ = [
    "ANSWER_EXAMPLE",
    "ANSWER_SCHEMA",
    "CHECK_VERSION",
    "IMAGE_ALIAS",
    "IMAGE_KINDS",
    "INSTRUCTIONS",
    "MIN_AGREEMENT",
    "PROMPT_VERSION",
    "PlanImageTranscribeTask",
    "RULES",
    "TASK_ID",
    "TEXTLESS_KINDS",
    "THINKING",
    "TRANSCRIPT_LABEL",
    "TRANSCRIPT_ORIGIN",
    "cell_ref",
    "cross_checked",
    "line_ref",
    "needs_second_read",
    "register",
    "transcript_payload",
    "transcription_candidates",
]
