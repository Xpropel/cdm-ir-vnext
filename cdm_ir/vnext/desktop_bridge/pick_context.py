"""Restate the on-screen pick as a fact inside the chat turn.

The pick chip lives in the renderer, so a turn like 「这个对象的参数是什么」
reaches the model with nothing to resolve: the model asks back instead of
calling a discovery tool. The renderer already restates the chip client-side
(``desktop/renderer/src/display/pickPayload.ts``), but callers that speak to
the HTTP API directly -- the QA gates, scripts, any future client -- never do,
and a persona-level ban on counter-questions did not hold. Composing the same
line server-side gives every caller the same turn.

Both restatements must be interchangeable, so the wording here mirrors
``pickContextLine`` field for field, and ``PICK_MARKER`` detects a line the
renderer (or a QA script splicing one in by hand) already added.

A dragged box is the same problem with no client-side half at all: the
renderer restates picks only, so 「这些构件的截面」 over a rubber-band selection
reaches the model with nothing but the words. ``REGION_MARKER`` covers it here.

A plan question is the third shape of the same problem. 「我上传的这份技术方案」
names nothing the model can look up, and the turn used to reach it with no
context at all, so the model narrated the plan.* calls it was about to make and
then asked which document was meant -- a name it could have read itself.
``PLAN_MARKER`` states the library instead, so the question has a referent.
"""

from __future__ import annotations

import re
from typing import Any, Mapping, Sequence

__all__ = [
    "CONTEXT_MARKERS",
    "CONTEXT_OPENING_RE",
    "CONTEXT_TITLES",
    "EMPTY_MARKER",
    "LEADING_CONTEXT_RE",
    "PICK_MARKER",
    "PICK_REFERENCE_RE",
    "PLAN_DOCUMENT_LIMIT",
    "PLAN_MARKER",
    "PLAN_WORD",
    "REGION_MARKER",
    "empty_selection_line",
    "pick_context_line",
    "plan_library_line",
    "region_context_line",
    "strip_injected_context",
    "title_without_injected_context",
    "with_pick_context",
]

# Mirrors PICK_REFERENCE_RE in pickPayload.ts:23 -- keep the two spellings
# identical. Only turns that point at the selection get the restatement, so
# plan routing keeps owning everything else.
#
# The second row is for a dragged box. Nobody asks 「这个」 about a rubber-band
# selection; they ask 「这些」 or 「框选的那几个」, and a list written for a
# single pick lets every one of those through untouched.
PICK_REFERENCE_RE = re.compile(
    "这个|这条|这根|这块|这道|该对象|该图元|该构件|选中|选的|刚点|当前对象|此对象"
    "|这些|这几|这一片|这片|框选|圈中"
)
# 「这个方案里…」 is a plan question wearing a demonstrative.
PLAN_WORD = "方案"
PICK_MARKER = "当前点选"
EMPTY_MARKER = "当前未选中任何对象"
REGION_MARKER = "当前框选"
PLAN_MARKER = "当前方案库"
# What a session title says when a context line left none of the user's words;
# the same wording as CONTEXT_KINDS in injectedContext.ts.
CONTEXT_TITLES = {
    PLAN_MARKER: "方案库相关提问",
    PICK_MARKER: "点选对象提问",
    REGION_MARKER: "框选范围提问",
    EMPTY_MARKER: "未选中对象时的提问",
}
CONTEXT_MARKERS = tuple(CONTEXT_TITLES)
# A library this long is already past the point where naming one more document
# helps the model choose; plan.list is the tool for the whole roll.
PLAN_DOCUMENT_LIMIT = 5
# Mirrors CONTEXT_OPENING / LEADING_CONTEXT in
# desktop/renderer/src/chat-dsh/injectedContext.ts. Every line composed here and
# in pickPayload.ts opens with a marker and then " " or "：", so
# 「（当前框选的这些构件）」 typed by the user is not one. A line ends at its
# last ）since plan titles may carry their own parentheses.
CONTEXT_OPENING_RE = re.compile("^（(" + "|".join(map(re.escape, CONTEXT_MARKERS)) + ")[ ：]")
LEADING_CONTEXT_RE = re.compile(CONTEXT_OPENING_RE.pattern + r"[^\n]*）[ \t]*(?:\r?\n|\Z)")


def strip_injected_context(text: str) -> str:
    """What the user typed, without the context lines prepended to the turn.

    Same rule as the renderer's ``splitInjectedContext``: only whole leading
    lines count, and a turn that is nothing but context keeps its text.
    """

    original = str(text or "")
    rest = original
    while match := LEADING_CONTEXT_RE.match(rest):
        rest = rest[match.end():]
    return rest if rest.strip() else original


def _closing_paren(text: str) -> int:
    """Index of the ）closing the （ at 0, or -1 when the text ends first."""

    depth = 0
    for index, char in enumerate(text):
        if char == "（":
            depth += 1
        elif char == "）":
            depth -= 1
            if depth == 0:
                return index
    return -1


def title_without_injected_context(title: str) -> str:
    """A session title without the context lines; mirrors ``titleWithoutInjectedContext``.

    Titles saved before ``clip_title`` dropped those lines are the first turn
    with its line breaks removed and cut to 40 characters, so a context line
    runs straight into the user's words, or fills the title and is cut before
    its closing ）. When nothing the user typed survives, the title names the
    kind of context instead.
    """

    rest = str(title or "").strip()
    fallback = ""
    while opening := CONTEXT_OPENING_RE.match(rest):
        fallback = fallback or CONTEXT_TITLES[opening.group(1)]
        # Without a line break, LEADING_CONTEXT_RE would run to a ）the user typed.
        line = LEADING_CONTEXT_RE.match(rest)
        end = line.end() if line and line.group(0).endswith("\n") else _closing_paren(rest) + 1
        if end <= 0:
            return fallback
        rest = rest[end:].strip()
    return rest or fallback


def _text(value: Any) -> str:
    return str(value).strip() if isinstance(value, str) else ""


def _number(value: Any) -> str:
    """Format like JS ``Array.join`` so both restatements produce one string."""

    number = float(value)
    if number.is_integer():
        return str(int(number))
    return repr(number)


def pick_context_line(active: Mapping[str, Any] | None) -> str:
    """The renderer's ``pickContextLine`` body, without its guard clauses."""

    if not isinstance(active, Mapping):
        return ""
    fields: list[str] = []
    handle = _text(active.get("handle"))
    drawing = _text(active.get("drawing_id"))
    kind = _text(active.get("kind"))
    label = _text(active.get("label"))
    scene = _text(active.get("scene_object_id"))
    building = [item for item in (active.get("building_object_ids") or []) if item]
    if handle:
        fields.append(f"handle={handle}")
    if drawing:
        fields.append(f"drawing_id={drawing}")
    if kind:
        fields.append(f"kind={kind}")
    if label:
        fields.append(f"label={label}")
    if scene:
        fields.append(f"scene_object_id={scene}")
    if building:
        fields.append(f"building_object_id={building[0]}")
    bbox = active.get("bbox")
    if isinstance(bbox, (list, tuple)) and len(bbox) == 4:
        try:
            fields.append("bbox=" + ",".join(_number(item) for item in bbox))
        except (TypeError, ValueError):
            pass
    # After the bbox, always: a restatement the model can hand back verbatim
    # needs the fields in a fixed order on both sides. An axis line's bbox
    # centre is its midpoint, so without the click the line names the entity
    # but not which of its intersections was meant.
    point = active.get("point")
    if isinstance(point, (list, tuple)) and len(point) == 2:
        try:
            fields.append("point=" + ",".join(_number(item) for item in point))
        except (TypeError, ValueError):
            pass
    if not fields:
        return ""
    return f"（{PICK_MARKER} {' '.join(fields)}）"


def region_context_line(
    region: Mapping[str, Any] | None,
    drawing_id: str = "",
) -> str:
    """Restate a dragged box the same way ``pick_context_line`` restates a pick.

    The fields are the ones ``ui.selection.resolve`` takes, so the model can
    pass the line straight back as a query. What it deliberately leaves out is
    how many objects the box holds: counting means resolving at compose time,
    and the count goes stale the moment the view pans, after which the model
    would be quoting a number nothing stands behind.

    ``drawing_id`` falls back to the open sheet. A box is world coordinates on
    whatever is on screen, and those coordinates can repeat on another sheet,
    so dropping the drawing invites the cross-sheet match the box itself rules
    out. This is not the guess a bare handle makes about its drawing -- the
    user drew this box on this sheet.
    """

    if not isinstance(region, Mapping):
        return ""
    try:
        box = [float(region[key]) for key in ("xmin", "ymin", "xmax", "ymax")]
    except (KeyError, TypeError, ValueError):
        return ""
    fields: list[str] = []
    drawing = _text(region.get("drawing_id")) or _text(drawing_id)
    if drawing:
        fields.append(f"drawing_id={drawing}")
    # A click that never dragged arrives as a zero-area box. It is still a
    # selection the user can see, so it is stated as one; resolve widens
    # degenerate boxes by GROUND_DEGENERATE_BOX_TOLERANCE at the other end.
    fields.append("bbox=" + ",".join(_number(item) for item in box))
    return f"（{REGION_MARKER} {' '.join(fields)}）"


def empty_selection_line(drawing_id: str = "") -> str:
    """State the empty canvas as a fact.

    A ban ("do not invent parameters") is a rule the model may or may not
    follow; "nothing is selected" is a fact it has to reason from.
    """

    drawing = _text(drawing_id)
    suffix = f"，drawing_id={drawing}" if drawing else ""
    return f"（{EMPTY_MARKER}：画布上没有 active_object{suffix}）"


def plan_library_line(documents: Sequence[Mapping[str, Any]] | None) -> str:
    """Name the plan documents the project holds.

    ``「我上传的这份技术方案」`` points at something only the uploader can see.
    The model reads the ban on counter-questions, writes out the plan.* calls it
    means to make, and then asks for the document name anyway -- it treats the
    missing referent as the blocker, not the missing permission. Naming the
    library removes the blocker; it is a fact the model can act on, not another
    instruction telling it to act.

    An empty sequence yields no line. Two different situations reach this
    function looking alike -- a project with no plans, and a plan.list that
    errored or found no index -- and only the first is a fact. Stating 「方案库
    为空」 on the second would be the invention ``state_empty`` exists to avoid,
    so the caller is left to say nothing rather than guess which one it had.
    """

    if not documents:
        return ""
    shown = list(documents)[:PLAN_DOCUMENT_LIMIT]
    cards: list[str] = []
    for document in shown:
        if not isinstance(document, Mapping):
            continue
        fields: list[str] = []
        entry_id = _text(document.get("inbox_entry_id"))
        title = _text(document.get("title"))
        original = _text(document.get("original_name"))
        if entry_id:
            fields.append(f"inbox_entry_id={entry_id}")
        if title:
            fields.append(f"title={title}")
        # The uploader recognises the filename, the parser recognises the
        # heading it found inside, and the two disagree often enough that
        # dropping either one loses the word the user actually typed.
        if original and original != title:
            fields.append(f"original_name={original}")
        if fields:
            cards.append(" ".join(fields))
    if not cards:
        return ""
    total = len(documents)
    head = f"共 {total} 份" if total == len(cards) else f"共 {total} 份，列出前 {len(cards)} 份"
    return f"（{PLAN_MARKER} {head}：" + "；".join(cards) + "）"


def with_pick_context(
    text: str,
    active: Mapping[str, Any] | None,
    *,
    region: Mapping[str, Any] | None = None,
    drawing_id: str = "",
    state_empty: bool = False,
    plan_documents: Sequence[Mapping[str, Any]] | None = None,
) -> str:
    """Prepend the selection fact to ``text`` when the turn points at it.

    A pick and a box are mutually exclusive in the snapshot (display.py:413),
    so the order below decides nothing; it only says which one wins if a caller
    hands over both anyway.

    ``state_empty`` stays False whenever the caller cannot prove the canvas is
    empty (no snapshot yet): an unverified 「什么都没选」 would be its own
    invention.

    A plan question keeps winning over a pick, as it did when it returned bare:
    「这个方案里的立杆间距」 wears a demonstrative but asks about the document,
    and answering it with the handle under the cursor points at the wrong fact.
    What changes is which fact it gets instead of the pick.
    """

    if any(marker in text for marker in CONTEXT_MARKERS):
        return text
    if PLAN_WORD in text:
        line = plan_library_line(plan_documents)
        return f"{line}\n{text}" if line else text
    if not PICK_REFERENCE_RE.search(text):
        return text
    line = pick_context_line(active) or region_context_line(region, drawing_id)
    if not line and state_empty:
        line = empty_selection_line(drawing_id)
    if not line:
        return text
    return f"{line}\n{text}"
