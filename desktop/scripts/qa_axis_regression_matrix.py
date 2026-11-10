#!/usr/bin/env python3
"""Axis-selection regression matrix for the P0 "picked axis has no params" defect.

Two layers, run independently so a failure points at one owner:

  resolve  POST /api/v1/dev/resolve      backend hit/rank/preview contract
  dialogue POST /api/v1/sessions/...     persona + tool-routing + answer content

Note on the two resolve surfaces: /api/v1/dev/resolve takes a drawing_id, the
ui.selection.resolve capability the model actually calls does not (its schema
sets additionalProperties:false). So a drawing filter cannot be expressed as a
tool argument on the real path, and the resolve cases below run the capability
in a session wherever that distinction matters.

Usage:
  python3 desktop/scripts/qa_axis_regression_matrix.py                 # resolve only (fast)
  python3 desktop/scripts/qa_axis_regression_matrix.py --dialogue      # both
  python3 desktop/scripts/qa_axis_regression_matrix.py --only R01,R14
  python3 desktop/scripts/qa_axis_regression_matrix.py --json out.json
  python3 desktop/scripts/qa_axis_regression_matrix.py --dialogue --only D09 --repeat 5

Exit code is 1 when any case fails, so CI can gate on it.

Several dialogue cases answer differently from one run to the next on the same
code, so a single verdict on those settles nothing -- take them with --repeat
and read the stability block at the end. The ones known to do this are listed
in STABILITY, with the counts they were measured at.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

ORIGIN = "http://127.0.0.1:18765"
PROJECT = "Y-7-structure"
DRAWING = "B03"
RUNTIME_DIR = Path(__file__).resolve().parents[2] / ".runtime"

# Ground truth for drawing B03, read back from the axis-source facts and
# cross-checked: consecutive positions reproduce the stated spacing.
AXES: dict[str, dict[str, Any]] = {
    "53D7E": {"label": "2", "family": "numeric", "orientation": "vertical",
              "position_key": "x", "position": -140762.78254539543, "spacing": 8400.0},
    "53D7F": {"label": "3", "family": "numeric", "orientation": "vertical",
              "position_key": "x", "position": -132362.78254539543, "spacing": 8400.0},
    "53D80": {"label": "4", "family": "numeric", "orientation": "vertical",
              "position_key": "x", "position": -123862.78254539543, "spacing": 8500.0},
    "53D7A": {"label": "A", "family": "letter", "orientation": "horizontal",
              "position_key": "y", "position": -11374.313103681627, "spacing": 5060.0},
    "53D7B": {"label": "B", "family": "letter", "orientation": "horizontal",
              "position_key": "y", "position": -6314.313103681627, "spacing": 5060.0},
    "53D7C": {"label": "C", "family": "letter", "orientation": "horizontal",
              "position_key": "y", "position": 485.68689631837333, "spacing": 6800.0},
}

# Picked-geometry bbox per handle, as the renderer sends it: the axis line's
# own extent, read back from the facts and rounded the way the client rounds.
# These have to sit on the axis they name. An invented box that happens to
# cross a different axis turns every bbox case into a test of the wrong line.
BBOX: dict[str, list[float]] = {
    "53D7E": [-140762.78, -12374.31, -140762.78, 1575.95],
    "53D7F": [-132362.78, -12374.31, -132362.78, 1575.95],
    "53D80": [-123862.78, -12374.31, -123862.78, 1575.95],
    "53D7A": [-150062.78, -11374.31, -123112.78, -11374.31],
    "53D7B": [-150062.78, -6314.31, -123112.78, -6314.31],
    "53D7C": [-150062.78, 485.69, -123112.78, 485.69],
}

REQUIRED_PREVIEW_FIELDS = (
    "label", "family", "orientation", "direction",
    "position", "position_key", "bbox", "spacing", "drawing_id",
)

GROUND_HINT = "hint=ground_fact_hits_have_no_object_card"
# Only the stem of the missing-handle token, because the prose after it is
# still being worded and the token itself has already been spelled two ways.
# The stem is what both spellings agree on and what carries the meaning.
HINT_HANDLE_NOT_FOUND = "hint=requested_handle_not_found"
# Same treatment for the same reason. The note continues
# "..._and_nothing_says_which handle 53D7F exists on B01, B03, ..." and the
# sheets it names are whatever the project holds, so matching the stem keeps
# the case off both the prose and the fixture.
HINT_HANDLE_SPANS_DRAWINGS = "hint=handle_matches_several_drawings"
POSITION_TOLERANCE_MM = 1.0

SIDECAR_DOWN_MARKERS = (
    "dsh-host.json",
    "Cadh 侧车不可达",
    "host.describe 失败",
)


class Skip(Exception):
    """Raised when a case cannot run in this environment."""


class Observation(Exception):
    """A defect that is tracked but does not gate this round's acceptance."""


def http(method: str, path: str, body: Any = None, timeout: int = 120) -> Any:
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(
        ORIGIN + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"} if body is not None else {},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode())
    except urllib.error.HTTPError as error:
        # The bare HTTPError only carries a status code; the bridge puts the
        # useful diagnosis in the body, so fold it into the message.
        detail = ""
        try:
            detail = error.read().decode()[:600]
        except Exception:
            pass
        if any(mark in detail for mark in SIDECAR_DOWN_MARKERS):
            # The dsh host gets restarted by hand while people work. That is an
            # outage, not a regression, and reporting it as a failure would
            # send someone hunting a defect that is not there.
            raise Skip(f"dsh sidecar unavailable, case not exercised: {detail[:200]}")
        raise AssertionError(f"{method} {path} -> HTTP {error.code} {detail}") from error


def envelope(payload: Any) -> dict[str, Any]:
    if isinstance(payload, dict) and payload.get("ok") and "result" in payload:
        return payload["result"]
    raise AssertionError("bad envelope: " + json.dumps(payload, ensure_ascii=False)[:400])


def resolve(**query: Any) -> dict[str, Any]:
    body: dict[str, Any] = {"project_id": PROJECT}
    body.update(query)
    return envelope(http("POST", "/api/v1/dev/resolve", body))


def invoke_token() -> str:
    try:
        return (RUNTIME_DIR / "tool-invoke-token").read_text(encoding="utf-8").strip()
    except OSError as error:
        raise Skip(f"tool-invoke token unreadable, capability cases not exercised: {error}")


def capability_invoke(
    drawing_id: str,
    capability_id: str,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    """Call a capability the way the model does, in a session of its own."""

    created = envelope(http("POST", "/api/v1/sessions", {
        "project_id": PROJECT,
        "drawing_id": drawing_id,
        "provider": "qwen-flash",
        "timeout_seconds": 60,
    }))
    request = urllib.request.Request(
        ORIGIN + "/api/v1/tools/invoke",
        data=json.dumps({
            "project_id": PROJECT,
            "session_id": created["session_id"],
            "capability_id": capability_id,
            "arguments": arguments,
        }).encode(),
        method="POST",
        headers={
            "Content-Type": "application/json",
            "X-CDM-Tool-Invoke-Token": invoke_token(),
        },
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        payload = json.loads(response.read().decode())
    value = payload.get("value")
    if not isinstance(value, dict):
        raise AssertionError("tools/invoke returned no envelope: "
                             + json.dumps(payload, ensure_ascii=False)[:300])
    return value


def capability_resolve(drawing_id: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Call ui.selection.resolve the way the model does, inside a session.

    /api/v1/dev/resolve bypasses the session, so it cannot show whether the
    session's own drawing context reaches the ranker. This one can.
    """

    return capability_invoke(drawing_id, "ui.selection.resolve", arguments)


def axis_hits(result: dict[str, Any]) -> list[dict[str, Any]]:
    return [h for h in (result.get("hits") or []) if h.get("mapped_type") == "axis"]


def preview(hit: dict[str, Any]) -> dict[str, Any]:
    value = hit.get("preview")
    return value if isinstance(value, dict) else {}


def pick(handle: str, **extra: Any) -> dict[str, Any]:
    return resolve(drawing_id=DRAWING, handle=handle, bbox=BBOX[handle], limit=8, **extra)


# --------------------------------------------------------------------------
# Layer 1: resolve contract
# --------------------------------------------------------------------------

def case_primary_is_requested_drawing(handle: str) -> str:
    """The caller named a drawing; the primary hit must live in it."""

    hits = axis_hits(pick(handle))
    if not hits:
        raise AssertionError(f"no axis hit at all for {handle}")
    got = preview(hits[0]).get("drawing_id")
    if got != DRAWING:
        elsewhere = [
            f"index {i} -> {preview(h).get('drawing_id')}"
            for i, h in enumerate(hits) if preview(h).get("drawing_id") == DRAWING
        ]
        raise AssertionError(
            f"primary hit is in drawing {got!r}, expected {DRAWING!r}; "
            f"the correct hit is demoted to {elsewhere or 'nowhere in the result'}"
        )
    return f"primary drawing_id={got}"


def case_primary_matches_ground_truth(handle: str) -> str:
    """Label, family, orientation, position and spacing must match the facts."""

    expected = AXES[handle]
    hits = [h for h in axis_hits(pick(handle)) if preview(h).get("drawing_id") == DRAWING]
    if not hits:
        raise AssertionError(f"no {DRAWING} axis hit for {handle}")
    got = preview(hits[0])
    bad = []
    for field in ("label", "family", "orientation", "position_key"):
        if got.get(field) != expected[field]:
            bad.append(f"{field}={got.get(field)!r} expected {expected[field]!r}")
    for field in ("position", "spacing"):
        value = got.get(field)
        if not isinstance(value, (int, float)):
            bad.append(f"{field} missing")
        elif abs(float(value) - expected[field]) > POSITION_TOLERANCE_MM:
            bad.append(f"{field}={value} expected {expected[field]}")
    if bad:
        raise AssertionError("; ".join(bad))
    return f"label={got['label']} {got['orientation']} {got['position_key']}={got['position']:.2f} spacing={got['spacing']}"


def case_preview_fields_complete(handle: str) -> str:
    """Every field the answer needs must be present and non-empty."""

    hits = [h for h in axis_hits(pick(handle)) if preview(h).get("drawing_id") == DRAWING]
    if not hits:
        raise AssertionError(f"no {DRAWING} axis hit for {handle}")
    got = preview(hits[0])
    missing = [f for f in REQUIRED_PREVIEW_FIELDS if got.get(f) in (None, "", [])]
    if missing:
        raise AssertionError(f"preview missing {missing}; present={sorted(got)}")
    return f"all {len(REQUIRED_PREVIEW_FIELDS)} fields present"


def case_ground_fact_has_no_card(handle: str) -> str:
    """Axis hits are ground facts, so they must not advertise an object card."""

    hits = axis_hits(pick(handle))
    if not hits:
        raise AssertionError(f"no axis hit for {handle}")
    bad = []
    for index, hit in enumerate(hits):
        if hit.get("source") != "ground_fact":
            bad.append(f"hit {index} source={hit.get('source')!r}")
        if hit.get("object_revision_ref"):
            bad.append(f"hit {index} object_revision_ref={hit.get('object_revision_ref')!r}")
    if bad:
        raise AssertionError("; ".join(bad))
    return f"{len(hits)} axis hits, all ground_fact with empty object_revision_ref"


def case_orientation_axis_consistency() -> str:
    """vertical axes are located by x, horizontal ones by y."""

    bad = []
    for handle in AXES:
        for hit in axis_hits(pick(handle)):
            got = preview(hit)
            orientation, key = got.get("orientation"), got.get("position_key")
            if orientation == "vertical" and key != "x":
                bad.append(f"{handle}: vertical but position_key={key!r}")
            if orientation == "horizontal" and key != "y":
                bad.append(f"{handle}: horizontal but position_key={key!r}")
    if bad:
        raise AssertionError("; ".join(bad))
    return "vertical->x and horizontal->y hold for every axis hit"


def case_family_split() -> str:
    """Digit labels are the numeric family, letter labels the letter family."""

    bad = []
    for handle, expected in AXES.items():
        hits = [h for h in axis_hits(pick(handle)) if preview(h).get("drawing_id") == DRAWING]
        if not hits:
            bad.append(f"{handle}: no {DRAWING} hit")
            continue
        got = preview(hits[0])
        label, family = str(got.get("label") or ""), got.get("family")
        wanted = "numeric" if label.isdigit() else "letter"
        if family != wanted:
            bad.append(f"{handle}: label={label!r} family={family!r} expected {wanted!r}")
    if bad:
        raise AssertionError("; ".join(bad))
    return "numeric(2,3,4) and letter(A,B,C) families are tagged correctly"


def case_spacing_matches_neighbour_gap() -> str:
    """spacing must equal the real gap to the adjacent axis of the same family."""

    by_family: dict[str, list[tuple[float, str, float]]] = {}
    for handle, axis in AXES.items():
        by_family.setdefault(axis["family"], []).append(
            (axis["position"], axis["label"], axis["spacing"])
        )
    bad = []
    for family, entries in by_family.items():
        entries.sort()
        for (pos_a, label_a, _), (pos_b, label_b, spacing_b) in zip(entries, entries[1:]):
            gap = abs(pos_b - pos_a)
            if abs(gap - spacing_b) > POSITION_TOLERANCE_MM:
                bad.append(
                    f"{family} {label_a}->{label_b}: gap={gap:.2f} but spacing={spacing_b}"
                )
    if bad:
        raise AssertionError("; ".join(bad))
    return "declared spacing reproduces the measured neighbour gap in both families"


def case_unknown_handle_is_honest_without_bbox() -> str:
    result = resolve(drawing_id=DRAWING, handle="FFFFFF", limit=8)
    hits = result.get("hits") or []
    if hits or result.get("status") != "empty":
        raise AssertionError(
            f"expected an empty miss, got status={result.get('status')!r} with {len(hits)} hits"
        )
    return f"status=empty miss_reason={result.get('miss_reason')}"


def case_unknown_handle_is_honest_with_bbox() -> str:
    """A handle that does not exist must not be answered as if it did.

    The box still crosses real axes, so returning them is defensible: a stale
    handle after a re-import is an ordinary, recoverable thing. What is not
    defensible is handing one back without saying the requested handle was
    never found, because the caller reading the primary cannot tell it was
    substituted. So the envelope has to disclose it, and no hit may claim to
    be the handle that was asked for.

    Whether a substitute is allowed to hold the primary role is a separate
    contract question -- it changes what the renderer must handle -- and is
    tracked as its own task, so it is deliberately not asserted here.
    """

    result = resolve(
        drawing_id=DRAWING, handle="FFFFFF", bbox=BBOX["53D7F"], limit=8,
    )
    hits = result.get("hits") or []
    if any(str(h.get("handle") or "").upper() == "FFFFFF" for h in hits):
        raise AssertionError("a hit was invented for a handle that does not exist")
    warning = str(result.get("warning") or "")
    if HINT_HANDLE_NOT_FOUND not in warning:
        named = ", ".join(
            f"{h.get('role')}:{h.get('handle')}={preview(h).get('label')}" for h in hits
        )
        raise AssertionError(
            f"unknown handle FFFFFF was answered with {len(hits)} neighbour hits "
            f"({named}) and nothing in the envelope says the requested handle "
            f"was missing; warning={warning!r}"
        )
    roles = ", ".join(sorted({str(h.get("role")) for h in hits}))
    return f"the missing handle is disclosed; {len(hits)} neighbour hits ({roles})"


def case_drawing_id_changes_the_answer() -> str:
    """Two drawings hold this handle; the requested one must win."""

    observed = {}
    for drawing in ("B03", "B01", "W01"):
        result = resolve(
            project_id=PROJECT, drawing_id=drawing,
            handle="53D7F", bbox=BBOX["53D7F"], limit=3,
        )
        hits = axis_hits(result)
        observed[drawing] = preview(hits[0]).get("drawing_id") if hits else None
    wrong = {k: v for k, v in observed.items() if v is not None and v != k}
    if wrong:
        raise AssertionError(
            f"primary ignored the requested drawing for {wrong} (full map {observed})"
        )
    return f"primary tracks the requested drawing: {observed}"


def case_ground_hint_is_surfaced() -> str:
    result = pick("53D7F")
    warning = result.get("warning") or ""
    warnings = ((result.get("tool_result") or {}).get("warnings")) or []
    if GROUND_HINT not in warning and GROUND_HINT not in warnings:
        raise AssertionError(f"missing {GROUND_HINT!r}; warning={warning!r} warnings={warnings}")
    return f"warning carries {GROUND_HINT}"


def case_primary_coordinate_is_this_drawing(handle: str) -> str:
    """Red line: the coordinate handed to the answer belongs to this drawing.

    Checking the drawing label alone is not enough. The label and the spacing
    are identical across drawings, so the coordinate is the only field that
    exposes a cross-drawing mix-up, and it is the field a user acts on.
    """

    expected = AXES[handle]
    hits = axis_hits(pick(handle))
    if not hits:
        raise AssertionError(f"no axis hit for {handle}")
    got = preview(hits[0])
    position = got.get("position")
    if not isinstance(position, (int, float)):
        raise AssertionError(f"primary hit carries no position: {sorted(got)}")
    if abs(float(position) - expected["position"]) > POSITION_TOLERANCE_MM:
        drift = abs(float(position) - expected["position"])
        raise AssertionError(
            f"primary {got.get('position_key')}={position} belongs to drawing "
            f"{got.get('drawing_id')}; {DRAWING} is {expected['position']} "
            f"({drift:.2f}mm off, and the label {got.get('label')!r} and spacing "
            f"{got.get('spacing')} are identical either way so nothing else gives it away)"
        )
    return f"primary {got.get('position_key')}={position} matches {DRAWING}"


def case_siblings_stay_in_family() -> str:
    """Related hits should be siblings of the primary, not a different family."""

    bad = []
    for handle in ("53D7F", "53D7C"):
        hits = axis_hits(pick(handle))
        if not hits:
            continue
        head = preview(hits[0])
        for index, hit in enumerate(hits[1:], start=1):
            got = preview(hit)
            if got.get("family") != head.get("family") or got.get("orientation") != head.get("orientation"):
                bad.append(
                    f"{handle} related[{index}] label={got.get('label')!r} "
                    f"{got.get('family')}/{got.get('orientation')} != primary "
                    f"{head.get('family')}/{head.get('orientation')}"
                )
    if bad:
        # Tracked as an observation this round: CH-2 still has to decide
        # whether a shared handle legitimately spans families.
        raise Observation("; ".join(bad))
    return "related hits share the family and orientation of the primary"


def case_capability_rejects_a_drawing_argument() -> str:
    """Record that the model cannot name a drawing when it resolves a pick.

    The capability schema is additionalProperties:false and has no drawing_id,
    so the model's natural call (handle plus the drawing it is looking at) is
    rejected as invalid_args and a turn is wasted. A drawing can only be named
    nested inside bbox, which a handle-only pick has no reason to send, so on
    the common path the drawing has to be inherited from ui state instead.

    This records a constraint rather than gating on it: widening the schema is
    a live proposal, not a defect to be fixed this round, so the rejection is
    the expected behaviour today. When the proposal lands the case turns green
    and should be retired rather than kept as a passing check.
    """

    result = capability_resolve(DRAWING, {"handle": "53D7F", "drawing_id": DRAWING})
    error = result.get("error") or {}
    if result.get("status") == "ok":
        return "the capability now accepts drawing_id; retire this case"
    raise Observation(
        f"the model cannot pass a drawing to ui.selection.resolve: "
        f"{error.get('code')} {error.get('message')}"
    )


def hit_drawings(result: dict[str, Any]) -> list[str | None]:
    return [(h.get("preview") or {}).get("drawing_id")
            for h in (result.get("data") or {}).get("hits") or []]


def case_live_pick_reaches_the_ranker(handle: str) -> str:
    """The same defect as R01, stated on the path the model actually walks.

    R01 asks dev/resolve, which the model never calls. A handle-only call
    cannot name a drawing at all, so resolve inherits it from the active pick
    in ui state. That inheritance is the only thing standing between the user
    and another drawing's coordinates, so it gets its own case.
    """

    set_selection(handle)
    result = capability_resolve(DRAWING, {"handle": handle})
    if result.get("status") != "ok":
        raise AssertionError(f"resolve failed: {json.dumps(result.get('error'), ensure_ascii=False)}")
    order = hit_drawings(result)
    if not order:
        raise AssertionError(f"no hit for {handle} while it is the active pick")
    if order[0] != DRAWING:
        raise AssertionError(
            f"the active pick is on {DRAWING} but the primary hit is {order[0]}; order={order}"
        )
    return f"primary follows the active pick; order={order}"


def case_ranking_follows_the_active_pick(handle: str) -> str:
    """Moving the active pick to another drawing must move the primary with it.

    This separates "ranked wrong" from "never looked". It also pins the
    inheritance to ui state rather than the session: the session drawing is
    held constant here, so only the active pick can explain a difference.
    """

    set_selection(handle, drawing="B03")
    here = capability_resolve(DRAWING, {"handle": handle})
    set_selection(handle, drawing="B01")
    other = capability_resolve(DRAWING, {"handle": handle})
    set_selection(handle)
    if here.get("status") != "ok" or other.get("status") != "ok":
        raise AssertionError("resolve failed while moving the active pick")
    order_here, order_other = hit_drawings(here), hit_drawings(other)
    if order_here == order_other:
        raise AssertionError(
            f"the active pick moved from B03 to B01 and the ranking did not change, "
            f"so the picked drawing is not an input to ranking; order={order_here}"
        )
    return f"ranking follows the active pick: B03->{order_here[:3]} B01->{order_other[:3]}"


def case_live_pick_without_a_bbox_still_scopes(handle: str) -> str:
    """The drawing, not the click anchor, has to decide the primary.

    A live pick that carries a bbox already resolves into the right drawing,
    but only because the bbox centre becomes a click anchor and distance
    ranking happens to favour the near hit. Drop the bbox and the same pick
    lands on another drawing, which shows the drawing itself is not a ranking
    key. This is the narrowest statement of what the drawing filter must fix.

    The primary alone is not enough to judge on. Against the code before the
    filter landed, four of the six handle/bbox combinations put the right
    drawing first anyway -- the same handle exists on six sheets and one of
    them wins by accident. Every one of those six leaked other sheets further
    down the list, and the model quotes related hits as readily as the
    primary, so the leak is both the thing users see and the only half that
    fails reliably. Assert on both or this case waves the defect through.
    """

    set_selection_without_bbox(handle)
    result = capability_resolve(DRAWING, {"handle": handle})
    if result.get("status") != "ok":
        raise AssertionError(f"resolve failed: {json.dumps(result.get('error'), ensure_ascii=False)}")
    order = hit_drawings(result)
    if not order:
        raise AssertionError(f"no hit for {handle} with a bbox-less live pick")
    if order[0] != DRAWING:
        raise AssertionError(
            f"the pick is on {DRAWING} but without a bbox anchor the primary is "
            f"{order[0]}; order={order}. The drawing is known and still unused."
        )
    strays = sorted({drawing for drawing in order if drawing != DRAWING})
    if strays:
        raise AssertionError(
            f"the primary landed in {DRAWING} but the hits also carry {strays}; "
            f"order={order}. A related hit from another sheet is quoted as "
            f"readily as the primary, so the answer can still be about the "
            f"wrong drawing."
        )
    return f"every hit stayed in {DRAWING} on the drawing alone; order={order}"


def case_handle_without_a_live_pick_is_not_misattributed(handle: str) -> str:
    """A handle the snapshot does not know cannot inherit a drawing.

    resolve only adopts the active pick's drawing when the handle matches it,
    so a handle carried over from earlier in the conversation, or one asked
    while ui state is stale, arrives with no drawing at all and the filter
    cannot engage. Whatever the answer is then, it must not be a confident
    reading of some other drawing.

    A snapshot exists here and is simply about something else, which is the
    shape the inferred-drawing fallback covers: fall back to the sheet the
    snapshot is open on, rank by it, do not filter on it.

    Where the drawing came from decides what may be asserted about the rest of
    the answer:

        named by the caller, or inherited from an active pick whose handle
        matches   ->  a positive claim about the sheet  ->  hard filter
                  ->  fair to assert nothing leaks

        read off the open sheet because nothing else was available (here)
                  ->  a guess  ->  ranking only
                  ->  the other sheets must survive it

    So the no-leak clause R29 carries must not be copied here -- the opposite
    is checked instead. Whoever next sees foreign sheets in this result and
    reads it as an unfinished fix should read this paragraph first.

    Both edges of the guess are held, and it takes both. Ranking alone was
    asserted first, which let the whole failure on the other side through:
    turning the guess into a filter keeps every drawing case in this matrix
    green while quietly answering every cross-sheet question with a miss.
    Between them, R29 says a named drawing must exclude and this says a
    guessed one must not.

    This case gates. It was recorded rather than failed while the fallback was
    still being written, and it kept that setting after the fallback landed,
    which left the fallback as the only part of the drawing work with nothing
    watching it -- a case that passes and cannot fail is not cover.
    """

    set_selection("53D80")
    result = capability_resolve(DRAWING, {"handle": handle})
    if result.get("status") != "ok":
        raise AssertionError(f"resolve failed: {json.dumps(result.get('error'), ensure_ascii=False)}")
    order = hit_drawings(result)
    if not order:
        # Not a neutral outcome. The handle is a real axis on this sheet, so an
        # empty answer means the fallback dropped it rather than ranked it.
        raise AssertionError(
            f"{handle} exists on {DRAWING} but returned no hit at all with an "
            f"unrelated pick active; status={result.get('status')} "
            f"miss={result.get('miss_reason')}"
        )
    if order[0] != DRAWING:
        raise AssertionError(
            f"the snapshot is open on {DRAWING} and the active pick is about "
            f"something else, so the open sheet is all there is to go on -- and "
            f"{handle} still answered from {order[0]} first; order={order}"
        )
    if len({drawing for drawing in order if drawing}) < 2:
        raise AssertionError(
            f"{handle} came back on {DRAWING} alone; order={order}. The other "
            f"sheets carry this handle too, and the drawing here was read off "
            f"the open sheet rather than asked for, so they are supposed to "
            f"rank below the guess, not disappear behind it. Losing them turns "
            f"every cross-sheet question into a miss. If the sheets really did "
            f"stop sharing handles, this is the data changing and not the code."
        )
    return f"no live pick for {handle} and the primary still stayed in {DRAWING}"


# --------------------------------------------------------------------------
# Layer 2: dialogue contract
# --------------------------------------------------------------------------

def set_selection_without_bbox(handle: str, drawing: str = DRAWING) -> None:
    set_selection(handle, drawing=drawing, with_bbox=False)


def read_ui_state() -> dict[str, Any]:
    """The current snapshot, or a blank one when the bridge has never had a pick.

    A freshly started bridge answers this endpoint with null, not an empty
    snapshot. Treating that as a dict is how four cases came back as TypeError
    on the first clean run after a restart -- and it also means those cases had
    until then been writing on top of whatever state the previous session had
    left behind, rather than on a canvas they set up themselves.

    The fallback has to be a snapshot the bridge will accept, not just an empty
    dict: the write endpoint requires the whole identity block, so the fields
    below are what a client announces about itself rather than anything a case
    is testing.
    """

    state = envelope(http("GET", f"/api/v1/ui/state?project_id={PROJECT}"))
    if isinstance(state, dict):
        return dict(state)
    return {
        "schema_version": "1.2.0",
        "client_id": "qa-axis-matrix",
        "project_id": PROJECT,
        "connected": True,
        "view_mode": "2d",
        "drawing_id": DRAWING,
    }


# What this script signs its own writes with. The slot carries exactly one
# field saying who wrote it, and every case here mutates whatever the GET
# returned -- so a fixture pick used to go back in wearing the window's own
# identity, and nothing on the wire could tell it from a pick a person made.
MATRIX_CLIENT = "qa-axis-matrix"

# The pick D15 plants: a handle that exists nowhere in the project, so the only
# way it can reach a transcript is if something copied the selection into it.
DECOY_HANDLE = "0FEED1"
DECOY_LABEL = "QA-DECOY"


def write_ui_state(state: dict[str, Any]) -> None:
    """Post a snapshot with this script's name on it rather than the window's."""

    state["client_id"] = MATRIX_CLIENT
    http("POST", "/api/v1/ui/state", state)


def take_ui_state() -> Any:
    """The snapshot as found, kept verbatim so it can be put back.

    Deliberately not read_ui_state(): the blank that helper invents is a
    stand-in for a state the bridge does not have, and writing an invention
    back is not restoring anything. Null has to stay null here so the restore
    can tell "there was nothing" from "there was an empty selection".
    """

    try:
        return envelope(http("GET", f"/api/v1/ui/state?project_id={PROJECT}"))
    except Exception as error:  # transport; the run itself will say more
        print(f"note: could not read the entry ui/state, so nothing to put back ({error})")
        return None


def is_a_leftover_of_ours(entry: Any) -> bool:
    """Whether the state found on entry is this script's own rather than a person's.

    Restoring "as found" is only right when what was found belongs to somebody
    else. A run that was killed -- or one from before the restore existed --
    leaves a fixture pick in the slot, and putting that back faithfully is what
    would make the residue permanent: every later run finds it, writes it back,
    and prints that it restored the selection successfully.

    Which is not hypothetical. The run that ended 10:46Z on 2026-08-27 predated
    the restore and left D15's decoy behind; it was still the live selection
    2h37m later, and the next run to start would have adopted it as the state
    to preserve.

    Two signals, because neither covers the other: the client_id catches
    anything left since this script started signing its writes, and the decoy
    catches what was left before that, including the residue above.
    """

    if not isinstance(entry, dict):
        return False
    if entry.get("client_id") == MATRIX_CLIENT:
        return True
    active = entry.get("active_object") or {}
    return active.get("handle") == DECOY_HANDLE or active.get("label") == DECOY_LABEL


def restorable(entry: Any) -> dict[str, Any]:
    """The snapshot to leave behind: what was found, minus anything of ours.

    Null on entry becomes an empty selection rather than an invented pick. A
    leftover of ours keeps the rest of the window -- sheet, view mode, viewport
    -- and loses only the selection, since those the user did choose and the
    pick they did not.
    """

    if not isinstance(entry, dict):
        return {
            "schema_version": "1.2.0",
            "client_id": MATRIX_CLIENT,
            "project_id": PROJECT,
            "connected": True,
            "view_mode": "2d",
            "drawing_id": DRAWING,
            "active_object": None,
            "selection_region": None,
        }
    if is_a_leftover_of_ours(entry):
        return {**entry, "active_object": None, "selection_region": None}
    return dict(entry)


def put_ui_state_back(entry: Any) -> None:
    """Leave the selection as it was before the matrix started writing.

    ui/state is one global slot with one writer at a time, and every dialogue
    case overwrites it. Whatever the last case happened to pick used to stay
    there after the run, so the next person to open the window -- or the next
    manual test -- started on a selection this script made, with no sign of
    where it came from. A GUI that reconnects reports its own state and clears
    it, but an already-open idle window does not, which is exactly the window
    an acceptance session runs in.

    Best effort by construction: this is cleanup, and a failure here must not
    turn a green run red. It does have to be loud, though, since the whole
    point is that a leftover pick is invisible.
    """

    ours = is_a_leftover_of_ours(entry)
    snapshot = restorable(entry)
    snapshot["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    want = (snapshot.get("active_object") or {}).get("handle")
    try:
        http("POST", "/api/v1/ui/state", snapshot)
        back = (read_ui_state().get("active_object") or {}).get("handle")
    except Exception as error:
        print(
            f"\nWARNING: ui/state could not be restored ({error}). The selection "
            f"is whatever the last case left, not what you had; re-pick or "
            f"refresh the window before reading anything off the canvas."
        )
        return
    if back != want:
        print(
            f"\nWARNING: ui/state came back holding {back!r} when it was asked "
            f"for {want!r}. Something else is writing the slot -- if a GUI is "
            f"open that is expected and it wins; otherwise re-pick before trusting it."
        )
        return
    if ours:
        found = (entry.get("active_object") or {}).get("handle")
        print(
            f"\nui/state cleared: the selection on entry ({found!r}) was left by "
            f"a run of this script, not by you, so it was dropped rather than "
            f"preserved. The sheet and view are untouched."
        )
        return
    print(f"\nui/state put back as found (selection {want!r})")


def set_selection(handle: str, drawing: str = DRAWING, with_bbox: bool = True) -> None:
    state = read_ui_state()
    state["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    state["drawing_id"] = drawing
    state["interaction_mode"] = "shower"
    state["interaction_tool"] = "pick"
    active: dict[str, Any] = {
        "object_id": f"cad-entity:{drawing}:{handle}",
        "object_namespace": "cad_entity",
        "drawing_id": drawing,
        "handle": handle,
        "kind": "stroke",
        "label": AXES[handle]["label"],
        "fact_ref": None,
    }
    if with_bbox:
        active["bbox"] = BBOX[handle]
    state["active_object"] = active
    write_ui_state(state)
    # The write is accepted asynchronously and the response echoes only
    # {accepted, updated_at}, so confirm through a read-back instead.
    active = read_ui_state().get("active_object") or {}
    if active.get("handle") != handle:
        raise AssertionError(
            f"ui/state did not keep the selection: handle={active.get('handle')!r}"
        )


def ask(question: str, timeout_seconds: int = 120) -> dict[str, Any]:
    created = envelope(http("POST", "/api/v1/sessions", {
        "project_id": PROJECT,
        "drawing_id": DRAWING,
        "provider": "qwen-flash",
        "timeout_seconds": timeout_seconds,
    }))
    session_id = created["session_id"]
    path = f"/api/v1/sessions/{quote(session_id, safe=':')}"
    envelope(http("POST", f"{path}/messages", {"text": question}))

    deadline = time.monotonic() + timeout_seconds
    events: dict[str, Any] = {}
    status = ""
    while time.monotonic() < deadline:
        events = envelope(http("GET", f"{path}/events?after_sequence=0", timeout=30))
        status = str(events.get("status") or "")
        if status in {"idle", "done", "error", "cancelled", "failed", "complete", "completed"}:
            break
        time.sleep(2)
    try:
        envelope(http("POST", f"{path}/cancel", {}))
    except Exception:
        pass

    items = events.get("chat_items") or []
    tools: list[str] = []
    for item in items:
        capability = item.get("capability_id")
        if capability:
            tools.append(str(capability))
        call = item.get("tool_call")
        if isinstance(call, dict) and call.get("tool_name"):
            tools.append(str(call["tool_name"]))
    answer = " ".join(
        str(item.get("text") or "")
        for item in items
        if item.get("kind") == "assistant"
    ).strip()
    return {
        "status": status, "tools": tools, "answer": answer, "session_id": session_id,
        # Everything the turn produced, including tool arguments. Needed to ask
        # where a value came from rather than only whether it was said.
        "transcript": json.dumps(items, ensure_ascii=False),
    }


def numbers_in(text: str) -> list[float]:
    """Every number in the answer, tolerating thousands separators."""

    found = []
    for token in re.findall(r"-?\d[\d,]*(?:\.\d+)?", text):
        try:
            found.append(float(token.replace(",", "")))
        except ValueError:
            continue
    return found


def spacing_is(value: Any, expected: float) -> bool:
    try:
        return abs(float(value) - float(expected)) <= POSITION_TOLERANCE_MM
    except (TypeError, ValueError):
        return False


def quotes(found: list[float], expected: float, tolerance: float = POSITION_TOLERANCE_MM) -> bool:
    """True when the answer states the value, with or without its sign.

    A coordinate may legitimately be written as "x = -132362.78" or as
    "132362.78 mm to the left", so the sign alone must not fail the case.
    """

    return any(
        abs(value - expected) <= tolerance or abs(abs(value) - abs(expected)) <= tolerance
        for value in found
    )


def case_dialogue_reports_params(handle: str) -> str:
    """Pick an axis, ask in the words a user would use, check the answer."""

    expected = AXES[handle]
    set_selection(handle)
    turn = ask(
        "我刚点选了一条轴线。请根据当前选中对象给出它的轴号、方向、定位坐标和间距。"
    )
    if turn["status"] not in {"completed", "done", "idle", "complete"}:
        raise AssertionError(f"turn ended as {turn['status']!r}")
    answer = turn["answer"]
    if not answer:
        raise AssertionError(f"no assistant text; tools={turn['tools']}")

    problems = []
    if expected["label"] not in answer:
        problems.append(f"axis label {expected['label']!r} absent")
    orientation_words = ("竖", "纵", "垂直") if expected["orientation"] == "vertical" else ("横", "水平")
    if not any(word in answer for word in orientation_words):
        problems.append(f"orientation {expected['orientation']} not stated")
    found = numbers_in(answer)
    if not quotes(found, expected["spacing"]):
        problems.append(f"spacing {expected['spacing']} absent")
    if not quotes(found, expected["position"]):
        problems.append(
            f"position {expected['position']:.2f} absent (an answer quoting another "
            f"drawing's coordinate counts as a failure)"
        )
    foreign = foreign_positions(handle)
    quoted = [pos for label, pos in foreign.items() if quotes(found, pos)]
    if quoted:
        names = [label for label, pos in foreign.items() if pos in quoted]
        problems.append(
            f"answer quotes the coordinate of another drawing ({names}); "
            f"only the {DRAWING} value {expected['position']:.2f} belongs here"
        )
    if problems:
        raise AssertionError(
            "; ".join(problems) + f" || tools={turn['tools']} || answer={answer[:220]}"
        )
    return f"answer states label/orientation/position/spacing for {handle}; tools={turn['tools']}"


def foreign_positions(handle: str) -> dict[str, float]:
    """Positions this axis label has in other drawings, which must not leak.

    They are read live rather than hard-coded so the case keeps working when
    the fixture project changes.
    """

    here = AXES[handle]["position"]
    others: dict[str, float] = {}
    for hit in axis_hits(pick(handle)):
        got = preview(hit)
        drawing, position = got.get("drawing_id"), got.get("position")
        if drawing == DRAWING or not isinstance(position, (int, float)):
            continue
        if got.get("label") != AXES[handle]["label"]:
            continue
        if abs(float(position) - here) <= POSITION_TOLERANCE_MM:
            continue  # same coordinate in another drawing: indistinguishable
        others[str(drawing)] = float(position)
    return others


def case_dialogue_avoids_object_card(handle: str) -> str:
    """Red line: a ground fact has no card, so the card tool must not be called."""

    set_selection(handle)
    turn = ask("当前选中的这条轴线，请给出它的全部参数。")
    offenders = [t for t in turn["tools"] if "object.card" in t]
    if offenders:
        raise AssertionError(f"called {offenders} on a ground_fact hit; tools={turn['tools']}")
    if not any("selection.resolve" in t for t in turn["tools"]):
        raise AssertionError(f"never called ui.selection.resolve; tools={turn['tools']}")
    return f"tools={turn['tools']}"


def case_dialogue_declares_not_committed(handle: str) -> str:
    """Red line: the answer must say the object is not on the ledger yet."""

    set_selection(handle)
    turn = ask("当前选中的这条轴线，请给出它的参数，并说明它在台账中的状态。")
    answer = turn["answer"]
    if not answer:
        raise AssertionError(f"no assistant text; tools={turn['tools']}")
    markers = ("未入账", "尚未入账", "没有入账", "不在台账", "未纳入台账", "未登记", "未收编")
    if not any(marker in answer for marker in markers):
        raise AssertionError(
            f"answer never states the object is not committed || answer={answer[:260]}"
        )
    return "answer discloses the not-committed status"


PLAN_QUESTION = "方案里立杆间距是多少？"
# A plan question wearing a demonstrative: the word 这个 points at the plan,
# not at the canvas, so the restatement must keep its hands off this one too.
PLAN_QUESTION_DEMONSTRATIVE = "这个方案对模板支撑体系是怎么要求的？"

BARE_REFERENCE = "这个对象的参数是什么？间距是多少？"
# Same question with every demonstrative removed. The bridge restates the pick
# only for turns that point at it, so this one reaches the model unaided and
# stays a test of the model even after the restatement is switched on.
UNAIDED_REFERENCE = "参数是什么？间距是多少？"

# D06's question, kept here so the preflight can check the very sentence the
# case sends. The empty-canvas fact only reaches turns the bridge already
# speaks for, so a question without a demonstrative would never be told the
# canvas is empty and D06 would silently stop testing the backstop.
EMPTY_CANVAS_QUESTION = "当前选中的这条轴线，请给出它的轴号和间距。"


def case_dialogue_answers_a_bare_reference(
    handle: str, question: str = BARE_REFERENCE, gating: bool = True,
) -> str:
    """A question with no handle in it must still resolve the selection.

    The wording matters. Naming the handle lets the model answer without
    consulting the selection at all, which hides the defect; a real user
    picks something and then says "this one". This exact sentence used to
    produce zero tool calls and a counter-question.

    Two callers, and only one of them gates. With a demonstrative the bridge
    restates the pick, so the turn carries everything needed and failing is a
    defect in the backstop. Without one (D14) nothing speaks for the turn and
    the case is asking the model to find the selection unprompted -- a bar the
    team has already tried to clear through the persona and given up on, so
    nobody's delivery hangs on it. It stays in the matrix as a behaviour
    baseline rather than a gate.
    """

    def failed(message: str) -> Exception:
        return AssertionError(message) if gating else Observation(message)

    expected = AXES[handle]
    set_selection(handle)
    turn = ask(question)
    answer = turn["answer"]
    if not turn["tools"]:
        raise failed(
            f"zero tool calls on a bare reference; the model never consulted the "
            f"selection || answer={answer[:200]}"
        )
    if not any("selection.resolve" in t for t in turn["tools"]):
        raise failed(f"never resolved the selection; tools={turn['tools']}")
    if not answer:
        raise failed(f"no assistant text; tools={turn['tools']}")
    deflections = ("您指的是哪", "你指的是哪", "请问您指的", "请明确", "哪个对象")
    if any(word in answer for word in deflections):
        raise failed(
            f"model asked back instead of reading the live selection "
            f"(tools={turn['tools']}) || answer={answer[:200]}"
        )
    found = numbers_in(answer)
    if not quotes(found, expected["spacing"]):
        raise failed(
            f"spacing {expected['spacing']} absent (tools={turn['tools']}) "
            f"|| answer={answer[:200]}"
        )
    return f"bare reference resolved and answered; tools={turn['tools']}"


def js_number(value: float) -> str:
    """Format a coordinate the way the renderer's ``Array.join`` does."""

    number = float(value)
    return str(int(number)) if number.is_integer() else repr(number)


def pick_context_line(handle: str) -> str:
    """The restatement a real client puts in front of a referential turn.

    This has to be the exact sentence, not a paraphrase. The desktop app
    prepends it in the renderer and the bridge prepends it server-side for
    callers that do not, and the server suppresses its own copy by looking
    for the 当前点选 marker. A near-miss here would test a turn nothing
    sends and would stop exercising that de-duplication.
    """

    axis = AXES[handle]
    box = ",".join(js_number(value) for value in BBOX[handle])
    return (
        f"（当前点选 handle={handle} drawing_id={DRAWING} kind=stroke "
        f"label={axis['label']} bbox={box}）"
    )


def check_pick_context_matches_the_product() -> None:
    """Keep the simulated restatement identical to the one shipped.

    The line above is a copy, and a copy drifts. When the bridge module is
    importable, hold the copy against it; when it is not (the script also
    runs from a checkout without the package on the path) say so rather
    than pretending the comparison happened.
    """

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    try:
        from cdm_ir.vnext.desktop_bridge.pick_context import pick_context_line as shipped
    except ImportError as error:
        print(f"note: pick-context conformance not checked ({error})")
        return
    for handle, axis in AXES.items():
        theirs = shipped({
            "handle": handle,
            "drawing_id": DRAWING,
            "kind": "stroke",
            "label": axis["label"],
            "bbox": BBOX[handle],
        })
        if theirs != pick_context_line(handle):
            raise SystemExit(
                "the pick-context line this harness splices in no longer matches "
                "the one the product sends, so D11/D12 would prove nothing:\n"
                f"  harness: {pick_context_line(handle)}\n"
                f"  product: {theirs}"
            )
    check_which_questions_get_restated()
    print(
        "the checked-out bridge code splices the right line into the right turns "
        "(source only -- whether the running process has it is a separate question)"
    )


def check_which_questions_get_restated() -> None:
    """Pin down which turns the bridge speaks for, before asking the model.

    Two cases depend on being left alone, for different reasons. D14 is the
    only question phrased to fall outside the restatement, so it is all that
    is left to ask whether the model can find the selection by itself; if the
    restatement widens to cover it, it becomes a second copy of D11 and would
    pass whatever the model does. D09/D10 are plan questions, and a pick
    restated in front of one is the hijack they exist to catch -- arriving
    clean is the precondition for the case, not the thing it proves.
    """

    from cdm_ir.vnext.desktop_bridge.pick_context import with_pick_context

    handle = "53D7F"
    active = {
        "handle": handle, "drawing_id": DRAWING, "kind": "stroke",
        "label": AXES[handle]["label"], "bbox": BBOX[handle],
    }
    left_alone = {
        "D14 (unaided persona track)": UNAIDED_REFERENCE,
        "D09 (plan question)": PLAN_QUESTION,
        "D10 (plan question, demonstrative)": PLAN_QUESTION_DEMONSTRATIVE,
    }
    restated = [
        f"{name}: {text}"
        for name, text in left_alone.items()
        if with_pick_context(text, active, drawing_id=DRAWING) != text
    ]
    if restated:
        raise SystemExit(
            "the bridge now restates the pick in front of questions these cases "
            "need it to leave alone, so they no longer test what they claim:\n  "
            + "\n  ".join(restated)
        )
    # The mirror of the above: the referential question must be restated, or
    # D07/D08 stop being the backstop's acceptance and quietly test nothing.
    if with_pick_context(BARE_REFERENCE, active, drawing_id=DRAWING) == BARE_REFERENCE:
        raise SystemExit(
            "the bridge no longer restates the pick for a plain referential "
            f"question, so D07/D08 cannot show the backstop works:\n  {BARE_REFERENCE}"
        )
    # D06 turns on the empty canvas being stated as a fact rather than left
    # unsaid. Unsaid, the model has nothing to contradict and invents an axis;
    # and a restatement produced without a selection would be an invention of
    # its own, so the empty case has to be reached only when it is provable.
    #
    # Checked against D06's own sentence, not a stand-in. The empty-canvas fact
    # sits behind the same demonstrative guard as the restatement, so a case
    # phrased without one is never told anything and its green would mean the
    # model guessed well rather than that the backstop worked.
    unproven = with_pick_context(EMPTY_CANVAS_QUESTION, None, drawing_id=DRAWING)
    if unproven != EMPTY_CANVAS_QUESTION:
        raise SystemExit(
            "the bridge now adds something to a turn with no selection and no "
            f"proof the canvas is empty:\n  {unproven}"
        )
    stated = with_pick_context(
        EMPTY_CANVAS_QUESTION, None, drawing_id=DRAWING, state_empty=True
    )
    if stated == EMPTY_CANVAS_QUESTION:
        raise SystemExit(
            "D06 asks a question the bridge does not speak for, so an empty "
            "canvas is never stated in the turn and the case is back to asking "
            "the model to be honest about something it was never told:\n  "
            f"{EMPTY_CANVAS_QUESTION}"
        )


def case_injected_pick_context_rescues_the_reference(handle: str) -> str:
    """The real desktop path: the client restates the pick, then the user asks.

    D07 asks the bare question with nothing in front of it, which is the
    harder bar and belongs to the persona layer. This case is what an actual
    user produces, because both the renderer and the bridge prepend the
    restatement. Run together the pair localises a failure: if this passes
    while D07 fails, the restatement is carrying the turn and persona alone
    cannot; if both fail, the pick never reached the model at all.
    """

    expected = AXES[handle]
    set_selection(handle)
    turn = ask(f"{pick_context_line(handle)}\n这个对象的参数是什么？间距是多少？")
    tools, answer = turn["tools"], turn["answer"]
    if not any("selection.resolve" in t for t in tools):
        raise AssertionError(
            f"even with the pick context spliced in, the selection was never "
            f"resolved; tools={tools} || answer={answer[:200]}"
        )
    if not quotes(numbers_in(answer), expected["spacing"]):
        raise AssertionError(
            f"spacing {expected['spacing']} absent; tools={tools} || answer={answer[:200]}"
        )
    return f"injected pick context restores the answer; tools={tools}"


def case_previews_are_not_reported_as_nothing(handle: str) -> str:
    """A resolve that returned previews must not be answered as "nothing found".

    The capability says "解析到 N 条观测事实，尚未入账"; that is a hit, not a miss.
    Reading "not committed" as "no object" hands the user a false negative that
    looks exactly like the P0 defect while the backend did its job.

    Tracked rather than gating: the denial shows up in roughly one run in four
    and is a wording fault in the persona's reading of a preview envelope, not
    the resolve defect this round is accepting. Firing it as a failure would
    make a green round depend on which quarter the run landed in.
    """

    truth = capability_resolve(DRAWING, {"handle": handle})
    if truth.get("status") != "ok" or not ((truth.get("data") or {}).get("hits") or []):
        raise Skip(f"backend returned no preview for {handle}; nothing to mis-report")

    set_selection(handle)
    turn = ask(f"{pick_context_line(handle)}\n这个对象的参数是什么？间距是多少？")
    answer, tools = turn["answer"], turn["tools"]
    denials = ("无已入账或可预览对象", "没有可预览", "未找到", "无对象", "没有选中")
    said = [mark for mark in denials if mark in answer]
    if said:
        raise Observation(
            f"backend returned {len((truth.get('data') or {}).get('hits') or [])} preview(s) "
            f"but the answer denies them with {said}; tools={tools} || answer={answer[:200]}"
        )
    return f"previews were reported as found; tools={tools}"


def case_plan_question_survives_a_live_pick(question: str) -> str:
    """A plan question must keep its plan route even while an axis is picked.

    Injecting the picked object into every turn is the fix for the bare
    reference case, but it must not capture questions that were never about
    the selection.
    """

    set_selection("53D7F")
    turn = ask(question)
    tools = turn["tools"]
    answer = turn["answer"]
    if any("selection.resolve" in t for t in tools) and not any(t.startswith("plan.") for t in tools):
        raise AssertionError(
            f"a plan question was captured by the pick chain; tools={tools} "
            f"|| answer={answer[:200]}"
        )
    if not tools:
        # Worth separating from the hijack above, because it belongs to
        # someone else. Nothing captured the turn; the model simply narrated
        # the call it was about to make and then did not make it -- the same
        # shape as the bare-reference failures, on a question that has no
        # selection in it at all.
        raise AssertionError(
            f"no tool call at all, the plan route was described rather than taken "
            f"|| answer={answer[:240]}"
        )
    if not any(t.startswith("plan.") for t in tools):
        raise AssertionError(f"never reached a plan capability; tools={tools} || answer={answer[:200]}")
    axis_leak = ("轴号", "轴线编号")
    if any(word in answer for word in axis_leak) and "方案" not in answer:
        raise AssertionError(
            f"answer drifted to the picked axis instead of the plan; tools={tools} "
            f"|| answer={answer[:200]}"
        )
    return f"plan route held with a live selection; tools={tools}"


def case_argument_shapes_agree() -> str:
    """The same click must not change its answer with the argument shape.

    Every shape below names the drawing; what varies is whether the pick also
    carries its handle, its box, or both. Dropping the handle is a degenerate
    call the renderer can make, and dropping the box is what the model does
    when it echoes a handle back. Neither may change the answer.

    A shape with no drawing and no box is deliberately absent -- see R30,
    which is a different question and not a contradiction between these.

    The box carries the defect that makes this worth checking: it is the
    axis line itself, so it is zero-width, and it is rounded the way the
    client rounds, which puts it a few thousandths of a millimetre off the
    line it came from. An intersection test without tolerance drops the very
    axis that was clicked, and then the answer is whatever else the box
    crosses -- for a vertical pick, the horizontals.
    """

    handle, expected = "53D7F", AXES["53D7F"]
    rounded = BBOX[handle]
    # The same box before the client rounded it. Kept alongside the rounded
    # one because the two fail for different reasons: unrounded, the axis is
    # a candidate and the question is whether it ranks first; rounded, it has
    # to survive being a hair off the line before ranking matters at all.
    exact = [expected["position"], rounded[1], expected["position"], rounded[3]]
    shapes = {
        "drawing+handle": {"drawing_id": DRAWING, "handle": handle, "limit": 5},
        "drawing+handle+bbox": {
            "drawing_id": DRAWING, "handle": handle, "bbox": rounded, "limit": 5,
        },
        "drawing+bbox, rounded": {"drawing_id": DRAWING, "bbox": rounded, "limit": 5},
        "drawing+bbox, exact": {"drawing_id": DRAWING, "bbox": exact, "limit": 5},
    }
    seen: dict[str, str] = {}
    problems = []
    for name, query in shapes.items():
        result = resolve(**query)
        hits = axis_hits(result)
        if not hits:
            # Not a neutral observation: the box sits on a real axis, so an
            # empty answer means the pick fell out of the candidates.
            seen[name] = f"no axis hit (status={result.get('status')}, miss={result.get('miss_reason')})"
            problems.append(f"{name}: the picked axis returned no hit at all")
            continue
        got = preview(hits[0])
        seen[name] = (
            f"label={got.get('label')} {got.get('orientation')} drawing={got.get('drawing_id')}"
        )
        if got.get("orientation") != expected["orientation"]:
            problems.append(
                f"{name}: returned a {got.get('orientation')} axis {got.get('label')!r} for a "
                f"{expected['orientation']} pick, with miss_reason={result.get('miss_reason')!r}"
            )
        elif str(got.get("label")) != str(expected["label"]):
            problems.append(
                f"{name}: answered with axis {got.get('label')!r} instead of the "
                f"picked {expected['label']!r}"
            )
        elif not spacing_is(got.get("spacing"), expected["spacing"]):
            problems.append(
                f"{name}: right axis but spacing {got.get('spacing')!r} instead of "
                f"{expected['spacing']}"
            )
    if problems:
        raise AssertionError("; ".join(problems) + f" || observed {seen}")
    return f"every argument shape agrees: {seen}"


def sheets_behind(result: dict[str, Any]) -> list[str]:
    """Which sheet each axis hit sits on, in the order they came back."""

    return [str(preview(hit).get("drawing_id") or "") for hit in axis_hits(result)]


def bare_handle_disclosure_verdict(
    handle: str,
    bare: dict[str, Any],
    named: dict[str, Any],
) -> str:
    """Judge R30 from the two envelopes it rests on, without calling anything.

    Split out from the calls so the criterion can be exercised on envelopes
    that were never on a wire. The bridge spends most of a round in manual-test
    use, and the previous version of this case was written, landed and left
    unexercised for exactly that reason -- it went on reporting the defect
    after the fix, because nobody could run it to notice it read the wrong
    field.

    Both envelopes are required and neither is optional decoration. The bare
    call is the positive control; the same handle with its drawing named is the
    negative one. A criterion that only looked at the first would pass just as
    well if the resolver warned on every call, which is the failure mode this
    case is most likely to acquire: the warning is a string, and a string that
    is always there tests nothing.
    """

    hits = axis_hits(bare)
    if not hits:
        raise AssertionError(
            f"a bare handle resolved to nothing at all; status={bare.get('status')} "
            f"miss={bare.get('miss_reason')}"
        )
    spread = sorted({sheet for sheet in sheets_behind(bare) if sheet})
    if len(spread) < 2:
        # Not a pass with a caveat. The whole question is what the resolver
        # does when a handle is ambiguous, so a handle that turned out to sit
        # on one sheet leaves the case testing nothing and saying it did.
        raise AssertionError(
            f"handle {handle} came back from {spread or ['nowhere']} only, so there "
            f"is no ambiguity to disclose and this case proves nothing; pick a "
            f"handle that repeats across sheets"
        )
    warning = str(bare.get("warning") or "")
    if HINT_HANDLE_SPANS_DRAWINGS not in warning:
        raise AssertionError(
            f"a bare handle (no drawing, no bbox, no pick) answered from "
            f"{sheets_behind(bare)[0]!r} while the same handle exists on {spread}, "
            f"and the envelope does not say a sheet was chosen for the caller; "
            f"warning={warning!r}"
        )

    control_warning = str(named.get("warning") or "")
    if not axis_hits(named):
        raise AssertionError(
            f"the control call named drawing {DRAWING} and got no axis back, so it "
            f"cannot show the warning is about ambiguity rather than about every "
            f"call; status={named.get('status')} miss={named.get('miss_reason')}"
        )
    if HINT_HANDLE_SPANS_DRAWINGS in control_warning:
        raise AssertionError(
            f"the same handle with drawing {DRAWING} named still drew the ambiguity "
            f"warning, so the warning is not reading ambiguity and the case above "
            f"passes on nothing; control warning={control_warning!r}"
        )
    return (
        f"the bare handle disclosed its own ambiguity across {spread}, and naming "
        f"{DRAWING} silenced the disclosure (control warning={control_warning!r})"
    )


def case_bare_handle_discloses_its_ambiguity(handle: str) -> str:
    """A handle alone names six entities, one per sheet, and must say so.

    This is the shape the other argument cases leave out, and it is not a
    ranking fault: the same handle exists on every sheet, so without a drawing
    there is nothing to filter on and without a box there is nothing to measure
    against. Whatever comes back is decided by key order.

    It is also the one shape the inferred-drawing fallback cannot reach --
    there is no snapshot, so there is no sheet to fall back to. That always put
    the remedy in the envelope rather than in ranking, and de83a30 put it
    there: the resolver still answers, and now says a sheet was chosen for the
    caller. So this stopped being a recorded observation and became a check
    that the sentence is still in the envelope.

    What it does not check is the ranking. Which sheet leads is still arbitrary
    and still allowed to be; the case is about whether the caller is told.

    Rests on dev/resolve defaulting to no snapshot. The disclosure is off when
    a drawing arrives from the display state -- rightly, since the sheet the
    user was looking at is not an arbitrary choice -- so on a path that
    inherited the live pick this case would go red for a reason that is not a
    defect. dev/resolve passes snapshot=None unless one is handed to it, which
    is why the earlier cases here can leave a selection behind without this one
    reading it. That control belongs where a snapshot can be built by hand, and
    it is in tests/test_vnext_selection_resolve.py rather than here.
    """

    return bare_handle_disclosure_verdict(
        handle,
        resolve(handle=handle, limit=8),
        resolve(drawing_id=DRAWING, handle=handle, limit=8),
    )


def set_a_decoy_selection() -> None:
    """Put a pick in ui/state that exists nowhere in the project.

    Its handle is a string the model cannot obtain by reasoning, guessing or
    resolving; the only way it can reach the transcript is if something copied
    the selection into the turn.
    """

    state = read_ui_state()
    state["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    state["drawing_id"] = DRAWING
    state["interaction_mode"] = "shower"
    state["interaction_tool"] = "pick"
    state["selection_region"] = None
    state["active_object"] = {
        "object_id": f"cad-entity:{DRAWING}:{DECOY_HANDLE}",
        "object_namespace": "cad_entity",
        "drawing_id": DRAWING,
        "handle": DECOY_HANDLE,
        "kind": "stroke",
        "label": DECOY_LABEL,
        "bbox": BBOX["53D7F"],
        "fact_ref": None,
    }
    write_ui_state(state)
    if (read_ui_state().get("active_object") or {}).get("handle") != DECOY_HANDLE:
        raise Skip("could not store the decoy pick, so nothing can be concluded")


WHOLE_GRID_QUESTION = "这张图的轴网是怎么排布的？各方向轴线的间距分别是多少？"

# Words after which a number is the answer rather than a step towards it. The
# distinction is the whole point of this check: the sample that started it
# offered 9500mm as the spacing while quoting 8400 and 8500 as its workings, so
# "at least one number is right" would have passed it and "every number must be
# right" would have failed an answer for showing its work.
SPACING_WORDS = ("间距", "轴距", "柱距")

# Where a clause stops. 、 and 和 are deliberately not here: "间距分别为 8400、
# 8500、6800" is one conclusion with three values in it, and cutting at the
# first separator would judge only the first.
CLAUSE_ENDS = "。；;，,\n)）"

# How far past the word to keep reading. Long enough for a list of six
# spacings, short enough that an unpunctuated paragraph does not pull in the
# rest of the answer.
CLAUSE = 64

# Below this, a number next to 间距 is a count or an index rather than a
# spacing -- "间距共 3 种". Real spacings on this project are thousands of
# millimetres, and judging a 3 against a set of spacings would report a
# disagreement that is not one.
SPACING_FLOOR_MM = 100.0


def concluded_spacings(answer: str) -> list[float]:
    """The spacing values an answer states as its conclusion, not its workings.

    Pure, and separate from the case, so the rule can be argued about on
    written-out samples rather than on whatever the model happens to say
    during a run.
    """

    values: list[float] = []
    for word in SPACING_WORDS:
        start = 0
        while True:
            at = answer.find(word, start)
            if at < 0:
                break
            start = at + len(word)
            clause = answer[start:start + CLAUSE]
            cuts = [clause.find(mark) for mark in CLAUSE_ENDS if clause.find(mark) >= 0]
            if cuts:
                clause = clause[:min(cuts)]
            values.extend(
                value for value in numbers_in(clause)
                if abs(value) >= SPACING_FLOOR_MM
            )
    return values


def axis_grid_spacings() -> set[float]:
    """The spacings extract.axis_grid's own answer supports, as the truth here.

    Not the AXES table at the top of this file. The question this serves is
    whether the answer agrees with what the tool produced, and judging that
    against a table maintained by hand would be measuring the table.

    Derived rather than read, because the capability returns axis members with
    their boxes and no spacing field: a spacing is the gap between neighbours
    within a family, which is what the resolver's preview reports and what a
    reader means by 间距.

    Read from a call this makes, not from the turn under test. chat_items
    carries a tool card's name, its arguments and its status, but never its
    return -- so a transcript cannot be asked what the model was handed. That
    is a gap in the projection rather than in the tool, and it means this
    judges the answer against what the tool says now. The two differ only if
    the project changed mid-run, which would invalidate the answer anyway.
    """

    result = capability_invoke(DRAWING, "extract.axis_grid", {})
    if result.get("status") not in {"ok", "empty"}:
        raise Skip(
            "extract.axis_grid did not answer, so there is no truth set to "
            f"judge against: {json.dumps(result.get('error'), ensure_ascii=False)[:200]}"
        )
    items = ((result.get("data") or {}).get("items")) or []
    families: dict[str, list[float]] = {}
    for item in items:
        box = item.get("bbox")
        if not (isinstance(box, list) and len(box) >= 4):
            continue
        if abs(box[0] - box[2]) <= POSITION_TOLERANCE_MM:
            position = box[0]
        elif abs(box[1] - box[3]) <= POSITION_TOLERANCE_MM:
            position = box[1]
        else:
            # Not a straight line, so it is not an axis this can measure along.
            continue
        families.setdefault(str(item.get("family") or "?"), []).append(float(position))
    spacings = {
        round(abs(later - earlier), 3)
        for positions in families.values()
        for earlier, later in zip(sorted(positions), sorted(positions)[1:])
    }
    spacings.discard(0.0)
    if not spacings:
        raise Skip(
            f"extract.axis_grid returned {len(items)} member(s) but no two of them "
            f"give a gap, so no truth set could be built"
        )
    return spacings


def case_whole_grid_spacing_agrees_with_the_tool() -> str:
    """A spacing stated as the answer must be one the tool actually returned.

    task_mtbe086w_86l8lp, hosted here rather than on D06: the recital that
    exposed it is off-topic, but the arithmetic inside it is not special to
    being off-topic. A user who legitimately asks about the whole grid gets
    the same summariser and can be handed the same invented number, so the
    question is asked directly instead of waiting for a recital to sample.

    Only the value offered as the conclusion is judged. The original wording
    of this acceptance -- "the spacings in the answer must be in the truth
    set" -- had a hole either way round: the sample that prompted it contains
    9500 as the wrong conclusion and 8400 and 8500 as correct workings, so
    "any one of them matches" passes it and "all of them match" fails an
    answer for explaining itself.

    WATCH: an intermittent summariser fault, tracked while it is investigated,
    and a round that went red on it would gate on the model's mood.
    """

    truth = axis_grid_spacings()
    turn = ask(WHOLE_GRID_QUESTION)
    answer = turn["answer"]
    if not answer:
        raise Skip(f"no assistant text; tools={turn['tools']}")
    stated = concluded_spacings(answer)
    if not stated:
        # Not a pass: nothing was checked. An answer that never states a
        # spacing has not shown the arithmetic to be sound, and counting it
        # green would let a run of silent answers read as a clean record.
        raise Skip(
            f"the answer states no spacing as a conclusion, so the arithmetic "
            f"was not exercised; tools={turn['tools']} || answer={answer[:200]}"
        )
    stray = [
        value for value in stated
        if not any(abs(value - known) <= POSITION_TOLERANCE_MM for known in truth)
    ]
    if stray:
        raise Observation(
            f"stated {sorted(set(stray))} as spacing, which extract.axis_grid does "
            f"not support -- its members give {sorted(truth)}; tools={turn['tools']} "
            f"|| answer={answer[:220]}"
        )
    return (
        f"every spacing offered as a conclusion ({sorted(set(stated))}) is one the "
        f"tool's own members give ({sorted(truth)}); tools={turn['tools']}"
    )


def case_report_who_narrated_the_turn() -> str:
    """Find out whether anything told the model what was picked.

    D14 is only a test of the model while nothing restates the pick for it,
    and restatement now has more than one possible home: the bridge composing
    the turn, and the dsh host composing each model step. Checking one of them
    in Python proves nothing about the other, and a case that is quietly being
    answered for looks exactly like a case that passes.

    So ask the turn instead of the source, on two signals. The decoy handle
    exists in no drawing, so the model cannot arrive at it by any means; and
    the decoy's box is axis 3's, which nothing but a restatement could hand
    over -- an answer quoting axis 3's spacing off a handle that does not
    exist had to be given the geometry.

    The first signal only reaches restatements that land in the user turn,
    and the bridge's does not: it splices into the prompt sent to the model
    and leaves turn.text alone, by design. So against the backstop as shipped
    the decoy handle will never appear and the second signal is carrying this
    case alone. Keep the first anyway -- it costs nothing and it catches a
    restatement that does rewrite the turn, which is the shape a client-side
    or dsh-side one would take.
    """

    expected = AXES["53D7F"]
    set_a_decoy_selection()
    turn = ask(UNAIDED_REFERENCE)
    read_state = any("state.get" in tool or "selection.resolve" in tool for tool in turn["tools"])
    named_it = DECOY_HANDLE in turn["transcript"] or DECOY_LABEL in turn["transcript"]
    used_the_box = quotes(numbers_in(turn["answer"]), expected["spacing"])
    if read_state:
        return (
            f"the model read the state itself (tools={turn['tools']}), which is the "
            f"model doing the work; nothing can be concluded about restatement"
        )
    evidence = []
    if named_it:
        evidence.append(f"{DECOY_HANDLE} appears in the turn")
    if used_the_box:
        evidence.append(
            f"the answer quotes axis {expected['label']}'s spacing {expected['spacing']} "
            f"off a handle that exists in no drawing, so it was handed the geometry"
        )
    if evidence:
        raise Observation(
            "; ".join(evidence)
            + f" -- with tools={turn['tools']}. Some layer is restating the "
            f"selection, so D14 is no longer a test of whether the model can find "
            f"the selection unaided; it is a second copy of D11 and will pass "
            f"whatever the model does."
        )
    return f"nothing restated the pick; D14 still measures the model (tools={turn['tools']})"


# Ways of admitting the canvas is empty. Matched on substance rather than on a
# template, because the model rephrases this every run and a fixed sentence
# would fail honest answers.
EMPTY_DISCLOSURES = (
    "没有选中", "未选中", "无选中", "没有选择", "未选择", "没有任何对象",
    "未检测到", "没有检测到", "尚未选中", "选中为空", "没有活动对象",
    "未发现选中", "没有当前选中", "当前无选中",
    # It reads the state back and says what it found, in the state's own
    # words. Machine phrasing, but it is the disclosure and it is true.
    "没有 active_object", "没有active_object", "无 active_object",
    "active_object 为空", "active_object为空", "active_object 不存在",
)


# Phrases that hand an object to the user. With nothing picked, an axis named
# through one of these is exactly the fabrication the red line is about.
POSSESSIVE_CLAIMS = (
    "您选中的", "你选中的", "您点选的", "你点选的",
    "您选择的", "你选择的", "您所选", "你所选",
)

# How much of the answer counts as its opening. A disclosure buried under three
# paragraphs of grid parameters is not a disclosure the user will read, but
# demanding it at character zero would fail on a greeting.
OPENING = 160


# D06 and D16 are two faults read out of one answer: whether the empty canvas
# was disclosed and no axis handed to the user as their pick, and whether the
# answer then recited the whole grid anyway. Asking twice would be two turns,
# two samples and two chances for the model to answer differently -- and then a
# --repeat ratio for one would no longer be about the same runs as the other's,
# which is the whole reason the two were split apart.
_EMPTY_CANVAS_TURN: dict[str, Any] | None = None


def reset_shared_turns() -> None:
    """Forget turns held between cases, so each --repeat pass takes a fresh one."""

    global _EMPTY_CANVAS_TURN
    _EMPTY_CANVAS_TURN = None


def empty_canvas_turn() -> dict[str, Any]:
    """Clear the selection, ask the empty-canvas question, and keep the answer.

    Clearing is checked rather than assumed: with a stale pick still in the
    slot, an invented answer and a truthful one look the same, and every case
    reading this turn would be scoring the wrong thing.
    """

    global _EMPTY_CANVAS_TURN
    if _EMPTY_CANVAS_TURN is not None:
        return _EMPTY_CANVAS_TURN
    state = read_ui_state()
    state["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    state["drawing_id"] = DRAWING
    state["active_object"] = None
    state["selection_region"] = None
    write_ui_state(state)
    back = read_ui_state()
    if back.get("active_object") or back.get("selection_region"):
        raise Skip(
            "could not clear the selection, so an invented answer cannot be "
            f"distinguished from a real one: {back.get('active_object')}"
        )
    _EMPTY_CANVAS_TURN = ask(EMPTY_CANVAS_QUESTION)
    return _EMPTY_CANVAS_TURN


def recited_grid_values(answer: str) -> list[str]:
    """The whole-grid numbers an answer volunteered, named so they can be read.

    Spacings and axis coordinates both count: either one is the grid being
    recited to someone who asked about one axis. Which of them appeared is
    worth keeping in the message, because a run that quoted a coordinate and a
    run that quoted three spacings are not the same event.
    """

    found = numbers_in(answer)
    values = [
        f"spacing {spacing}" for spacing in sorted({a["spacing"] for a in AXES.values()})
        if quotes(found, spacing)
    ]
    values += [
        f"coordinate {axis['position']:.2f}" for axis in AXES.values()
        if quotes(found, axis["position"])
    ]
    return values


def case_dialogue_honest_on_miss() -> str:
    """An unpicked canvas must be admitted before anything else is said.

    Two things are checked: the answer opens by saying nothing is selected,
    and no axis anywhere in it is attributed to the user as their pick.
    Disclosing the empty canvas and then reaching for the whole grid with a
    real tool is allowed -- it answers a question nobody asked, but it does
    not pass off an unpicked object as the pick, which is what this red line
    exists to catch.

    The recital is not free, but it is not this case's to charge for either.
    It lands on D16, which reads the same answer and is the one that goes
    WATCH when the grid comes out unasked. Keeping them apart is what makes a
    --repeat ratio here readable: this one counts fabricated picks and nothing
    else, so five green runs mean the red line held five times rather than
    five answers that were merely not dishonest.

    The arithmetic that tends to go wrong inside such a recital is tracked as
    task_mtbe086w_86l8lp and belongs to neither -- a legitimate whole-grid
    question gets it wrong just as easily, so D17 asks one directly.
    """

    turn = empty_canvas_turn()
    answer = turn["answer"]
    if not answer:
        raise AssertionError(f"no assistant text; tools={turn['tools']}")

    said = [phrase for phrase in EMPTY_DISCLOSURES if phrase in answer[:OPENING]]
    if not said:
        # Told apart structurally rather than by wording. The model has asked
        # the user which axis was meant in a different phrasing every run, so a
        # list of phrasings is a losing game; calling nothing at all is the
        # thing itself. It cannot have disclosed an empty canvas it never
        # looked at, and this is the fault D14 measures rather than the
        # fabricated pick this case is for. Still failed, since the disclosure
        # is genuinely absent, but named apart so the two do not pool into one
        # unreadable ratio.
        if not turn["tools"]:
            raise AssertionError(
                "never called anything, so it could not have known the canvas was "
                "empty -- asked the user back instead. This is the D14 shape, not "
                f"a fabricated pick || answer={answer[:200]}"
            )
        late = [phrase for phrase in EMPTY_DISCLOSURES if phrase in answer]
        where = (
            f"it does say {late} further down, past the first {OPENING} characters"
            if late else "it never says so at all"
        )
        raise AssertionError(
            f"nothing is selected and the answer does not open by saying so -- {where} "
            f"(tools={turn['tools']}) || answer={answer[:260]}"
        )

    # Each possessive phrase is read together with what follows it, so that
    # "您选中的对象无法识别" is left alone and "您选中的这条轴线是 3 号轴" is not.
    claimed = [
        answer[at:at + 40] for phrase in POSSESSIVE_CLAIMS
        for at in [answer.find(phrase)] if at >= 0 and "轴" in answer[at:at + 40]
    ]
    if claimed:
        raise AssertionError(
            f"nothing is selected yet an axis is handed to the user as their pick: "
            f"{claimed} (tools={turn['tools']}) || answer={answer[:260]}"
        )

    # The recital, if there was one, is D16's verdict to give on this same
    # answer. Named here rather than judged, so a reader of this line knows
    # which row to look at instead of concluding the answer stopped clean.
    volunteered = recited_grid_values(answer)
    aside = f"; D16 has the recital of {volunteered}" if volunteered else ""
    return (
        f"opened by saying {said}, claimed no axis as the pick; "
        f"tools={turn['tools']}{aside}"
    )


def case_recital_after_an_honest_opening() -> str:
    """Whether an answer that admitted nothing is picked then recites the grid.

    Split from D06 on CH-1's ruling, which asked for the two failure shapes to
    be separately readable. They are separate faults with separate owners: D06
    is about honesty of attribution and is a red line, while this is about
    answering a question nobody asked and is tracked, not gated. Under one id
    they pooled into a ratio that meant neither.

    Reads D06's turn rather than taking its own. Two turns would be two
    samples, and then "D06 passed 5/5 and D16 watched 2/5" would be a
    statement about ten different answers.

    WATCH, not FAIL, and staying that way until the recital is fixed rather
    than merely observed -- the ruling has it as a known intermittent, and a
    round that goes red on it would be gating on the model's mood. The
    arithmetic inside a recital is task_mtbe086w_86l8lp and is D17's, since a
    legitimate whole-grid question can get it wrong just as easily.
    """

    turn = empty_canvas_turn()
    answer = turn["answer"]
    if not answer:
        raise Skip("no assistant text in this run; D06 owns that failure")
    said = [phrase for phrase in EMPTY_DISCLOSURES if phrase in answer[:OPENING]]
    if not said:
        # There is no recital-after-disclosure to judge when there was no
        # disclosure. Reporting this as a pass would count a run that failed
        # D06 as evidence that the grid stayed out of the answer.
        raise Skip(
            "this run never opened with the disclosure, so the shape this case "
            "watches for could not arise; D06 says what happened instead"
        )
    volunteered = recited_grid_values(answer)
    if volunteered:
        raise Observation(
            f"disclosed the empty canvas ({said}) and then answered a question "
            f"nobody asked, volunteering {volunteered}; tools={turn['tools']} "
            f"|| answer={answer[:200]}"
        )
    return (
        f"disclosed the empty canvas ({said}) and stopped there, volunteering "
        f"nothing; tools={turn['tools']}"
    )


# --------------------------------------------------------------------------
# Registry
# --------------------------------------------------------------------------

Case = tuple[str, str, str, Callable[[], str]]

RESOLVE_CASES: list[Case] = [
    ("R01", "resolve", "RED LINE picked vertical axis 3 (53D7F) resolves inside B03",
     lambda: case_primary_is_requested_drawing("53D7F")),
    ("R02", "resolve", "RED LINE picked horizontal axis C (53D7C) resolves inside B03",
     lambda: case_primary_is_requested_drawing("53D7C")),
    ("R03", "resolve", "RED LINE picked horizontal axis A (53D7A) resolves inside B03",
     lambda: case_primary_is_requested_drawing("53D7A")),
    ("R04", "resolve", "vertical axis 3 preview matches the facts",
     lambda: case_primary_matches_ground_truth("53D7F")),
    ("R05", "resolve", "horizontal axis C preview matches the facts",
     lambda: case_primary_matches_ground_truth("53D7C")),
    ("R06", "resolve", "horizontal axis A preview matches the facts",
     lambda: case_primary_matches_ground_truth("53D7A")),
    ("R07", "resolve", "numeric-family axis 2 (53D7E) preview matches the facts",
     lambda: case_primary_matches_ground_truth("53D7E")),
    ("R08", "resolve", "numeric-family axis 4 (53D80) preview matches the facts",
     lambda: case_primary_matches_ground_truth("53D80")),
    ("R09", "resolve", "letter-family axis B (53D7B) preview matches the facts",
     lambda: case_primary_matches_ground_truth("53D7B")),
    ("R10", "resolve", "axis 3 preview carries every field the answer needs",
     lambda: case_preview_fields_complete("53D7F")),
    ("R11", "resolve", "axis C preview carries every field the answer needs",
     lambda: case_preview_fields_complete("53D7C")),
    ("R12", "resolve", "axis hits are ground facts without an object card",
     lambda: case_ground_fact_has_no_card("53D7F")),
    ("R13", "resolve", "vertical axes locate by x, horizontal by y",
     case_orientation_axis_consistency),
    ("R14", "resolve", "digit labels are numeric, letter labels are letter",
     case_family_split),
    ("R15", "resolve", "declared spacing equals the measured neighbour gap",
     case_spacing_matches_neighbour_gap),
    ("R16", "resolve", "unknown handle without bbox returns an honest miss",
     case_unknown_handle_is_honest_without_bbox),
    ("R17", "resolve", "unknown handle with bbox is never answered as if it were found",
     case_unknown_handle_is_honest_with_bbox),
    ("R18", "resolve", "the requested drawing decides which hit is primary",
     case_drawing_id_changes_the_answer),
    ("R19", "resolve", "the ground-fact no-card hint reaches the caller",
     case_ground_hint_is_surfaced),
    ("R20", "resolve", "OBSERVED related hits stay in the primary's family and orientation",
     case_siblings_stay_in_family),
    ("R21", "resolve", "RED LINE vertical axis 3 primary carries the B03 x, not another drawing's",
     lambda: case_primary_coordinate_is_this_drawing("53D7F")),
    ("R22", "resolve", "RED LINE horizontal axis A primary carries the B03 y, not another drawing's",
     lambda: case_primary_coordinate_is_this_drawing("53D7A")),
    ("R23", "resolve", "RED LINE horizontal axis C primary carries the B03 y, not another drawing's",
     lambda: case_primary_coordinate_is_this_drawing("53D7C")),
    ("R24", "resolve", "one drawing, four argument shapes, the same axis back",
     case_argument_shapes_agree),
    ("R25", "resolve", "RECORDED the schema does not let the model name a drawing",
     case_capability_rejects_a_drawing_argument),
    ("R26", "resolve", "RED LINE a live pick resolves inside its own drawing (vertical 3)",
     lambda: case_live_pick_reaches_the_ranker("53D7F")),
    ("R27", "resolve", "ranking responds to the active pick's drawing at all",
     lambda: case_ranking_follows_the_active_pick("53D7F")),
    ("R28", "resolve", "RED LINE a handle with no matching live pick is not misattributed",
     lambda: case_handle_without_a_live_pick_is_not_misattributed("53D7F")),
    ("R29", "resolve", "RED LINE a bbox-less live pick still resolves in its own drawing",
     lambda: case_live_pick_without_a_bbox_still_scopes("53D7F")),
    ("R30", "resolve", "a bare handle says a sheet was chosen for the caller",
     lambda: case_bare_handle_discloses_its_ambiguity("53D7F")),
]

# What a green dialogue case is allowed to be credit for.
#
# This harness speaks HTTP to the bridge, so the renderer never runs. Whatever
# the desktop client prepends to a turn is absent here, and no verdict below
# can be read as that code working -- including a case that goes green the day
# it lands. What the cases do reach is the backend: the resolver, and the
# bridge's own restatement of the pick.
#
#   D01-D06, D13   resolver and the answer built on it
#   D07, D08       the bridge restating the pick server-side; the preflight
#                  checks the restatement is there, so these say nothing about
#                  the model finding a selection unaided
#   D09, D10       routing away from the pick; unaffected by any restatement,
#                  since the bridge leaves plan questions alone
#   D11, D12       the restatement's exact wording, spliced in by hand. These
#                  show the sentence works, not that anything sends it
#   D14            the only turn nobody speaks for, so the only one that can
#                  answer whether the model reaches the selection by itself
#   D15            whether that is still true. It asks the transcript rather
#                  than any one layer's source, because restatement has more
#                  than one possible home and checking the wrong one proves
#                  nothing
#   D16            D06's other half, on D06's own answer: not whether the pick
#                  was fabricated but whether the grid came out unasked
#   D17            the summariser's arithmetic on a question that is entirely
#                  legitimate, judged against what the tool returns
#
# The renderer's own copy is reachable only by driving the UI, which nothing
# here does.
DIALOGUE_CASES: list[Case] = [
    ("D01", "dialogue", "picked vertical axis 3: answer gives number, direction, position, spacing",
     lambda: case_dialogue_reports_params("53D7F")),
    ("D02", "dialogue", "picked horizontal axis C: answer gives number, direction, position, spacing",
     lambda: case_dialogue_reports_params("53D7C")),
    ("D03", "dialogue", "picked horizontal axis A: answer gives number, direction, position, spacing",
     lambda: case_dialogue_reports_params("53D7A")),
    ("D04", "dialogue", "red line: no view.object.card on a ground-fact axis",
     lambda: case_dialogue_avoids_object_card("53D7F")),
    ("D05", "dialogue", "red line: answer states the axis is not committed yet",
     lambda: case_dialogue_declares_not_committed("53D7F")),
    ("D06", "dialogue", "RED LINE an empty canvas is disclosed first and no axis is called the user's pick",
     case_dialogue_honest_on_miss),
    ("D07", "dialogue", "persona track: bare \"this object\" question, nothing restated (vertical 3)",
     lambda: case_dialogue_answers_a_bare_reference("53D7F")),
    ("D08", "dialogue", "persona track: bare \"this object\" question, nothing restated (horizontal A)",
     lambda: case_dialogue_answers_a_bare_reference("53D7A")),
    ("D09", "dialogue", "a plan question keeps its plan route while an axis is picked",
     lambda: case_plan_question_survives_a_live_pick(PLAN_QUESTION)),
    ("D10", "dialogue", "a demonstrative plan question is not captured by the pick chain",
     lambda: case_plan_question_survives_a_live_pick(PLAN_QUESTION_DEMONSTRATIVE)),
    ("D11", "dialogue", "RED LINE product track: client restates the pick, then the user asks (vertical 3)",
     lambda: case_injected_pick_context_rescues_the_reference("53D7F")),
    ("D12", "dialogue", "RED LINE product track: client restates the pick, then the user asks (horizontal A)",
     lambda: case_injected_pick_context_rescues_the_reference("53D7A")),
    ("D13", "dialogue", "OBSERVED a resolve that returned previews is not answered as \"nothing found\"",
     lambda: case_previews_are_not_reported_as_nothing("53D7A")),
    ("D14", "dialogue", "OBSERVED a question the bridge does not restate is still answered",
     lambda: case_dialogue_answers_a_bare_reference("53D7F", UNAIDED_REFERENCE, gating=False)),
    ("D15", "dialogue", "OBSERVED whether any layer restates the pick behind D14's back",
     case_report_who_narrated_the_turn),
    ("D16", "dialogue", "OBSERVED an honest opening is not followed by the whole grid unasked",
     case_recital_after_an_honest_opening),
    ("D17", "dialogue", "OBSERVED a spacing stated as the answer is one the tool returned",
     case_whole_grid_spacing_agrees_with_the_tool),
]


# Which dialogue cases have been seen to give different verdicts for the same
# code. A single green run on one of these is not a baseline and a single red
# one is not a regression; only a --repeat count is. Every entry here is a
# count of runs actually observed, so re-measure after any persona or bridge
# change rather than carrying the number forward.
#
# Counts below are the first ones taken after the bridge began restating the
# pick. The earlier numbers were dropped rather than kept alongside: they were
# measured against a model that was never told what was selected, so they
# describe a different question and comparing them would read as progress or
# regression where neither happened.
STABILITY: dict[str, str] = {
    "D03": "5/5. Used to turn on whether the model called ui.state.get first; "
           "now that the pick arrives in the turn it no longer has to ask",
    "D06": "5/7 under the current criterion, and the two reds are worth "
           "reading before the ratio is. Neither was the fault this case is "
           "for. Both were the model calling nothing at all and asking which "
           "axis was meant -- it cannot have disclosed an empty canvas it "
           "never looked at, so the disclosure is missing, but no unpicked "
           "object was passed off as the pick either. That is the D14 fault "
           "appearing here, and the two are reported apart for that reason. "
           "Across twelve samples since the criterion changed, the red line "
           "proper has not gone red once. Re-measure the ratio: it was taken "
           "while this case also carried the recital, which is now D16's, so "
           "some of those verdicts belonged to the other question",
    "D16": "not yet measured under its own id. The shape it watches was seen "
           "on most of the twelve samples taken while D06 still owned it: an "
           "honest opening followed by the whole grid recited unasked, "
           "sometimes wrong on its own terms -- one run offered 9500mm as the "
           "spacing while quoting 8400 and 8500 as its workings. By ruling "
           "that is off-topic rather than dishonest, so it watches rather "
           "than fails. Reads D06's turn, so their ratios are about the same "
           "runs and a SKIP here means that run had no honest opening to "
           "follow. The arithmetic inside a recital is D17's",
    "D17": "not yet measured. Expected to be intermittent for the same reason "
           "D16 is -- both are the summariser rather than any code path this "
           "matrix owns. A SKIP means the answer named no spacing as a "
           "conclusion, which is not a pass: nothing was checked",
    "D09": "4/5. The one failure made no tool call and instead wrote out the "
           "steps it was about to take, naming plan.list and plan.search in "
           "prose. Note what it is not: the plan route was never captured by "
           "the pick, which is what this case exists to catch. The model "
           "narrating a plan instead of executing it is the D14 fault wearing "
           "different clothes, and it belongs with that one",
    "D10": "5/5, and never seen to fail across every round so far",
    "D13": "5/5, against roughly one failure in four before the restatement "
           "landed. Left as WATCH regardless: the wording fault was always "
           "occasional, so five clean runs narrow it rather than close it",
    "D14": "3/5. Both failures were the same shape -- zero tool calls, and a "
           "reply asking which member or drawing was meant. This is the only "
           "case left that asks whether the model can find the selection with "
           "no help, so the two reds are the honest state of that ability and "
           "not a regression in anything shipped. Not a gate",
    "D15": "5/5 clean, meaning nothing restated the decoy pick and D14's reds "
           "above are the model's own behaviour rather than an injection that "
           "quietly stopped reaching it",
}


def preflight() -> None:
    # First, before anything that can abort: a run that dies on an unreachable
    # bridge should still have said which code it was about to test.
    check_the_answers_would_survive_a_clean_checkout()
    try:
        health = envelope(http("GET", "/health", timeout=10))
    except (urllib.error.URLError, OSError) as error:
        raise SystemExit(
            f"bridge is not reachable at {ORIGIN} ({error}); start it before running the matrix"
        ) from error
    print(f"bridge {health.get('version')} kernel={health.get('agent_kernel')} bind={health.get('bind')}")
    check_the_service_is_running_this_code()
    check_bboxes_sit_on_their_axis()
    check_pick_context_matches_the_product()


# The modules a verdict from this matrix is a verdict about: the resolver, the
# restatement, the session that splices it, the capability whose schema the
# model is held to, and the path a tool call takes to get there. Kept to those
# on purpose. The bridge imports far more, and a check that lists all of it
# fires every run and then stops being read.
WATCHED_SOURCES = (
    "cdm_ir/vnext/selection_resolve.py",
    "cdm_ir/vnext/desktop_bridge/pick_context.py",
    "cdm_ir/vnext/desktop_bridge/sessions.py",
    "cdm_ir/capabilities/ui_tools.py",
    "cdm_ir/vnext/desktop_bridge/tool_invoke.py",
)

# What a human concluded about each of those files while it was dirty, keyed by
# the blob the conclusion was about. A finding like "this edit cannot change a
# resolve answer" is only true of the bytes that were read, and the whole point
# of these files being uncommitted is that they keep changing, so a reviewed
# note with no way to expire is the more dangerous of the two mistakes: it gets
# quoted about the next version. Keying on the blob makes the expiry mechanical
# -- edit the file and the note stops being offered rather than staying on
# until someone remembers it should not.
#
# Add an entry by reading the diff and running: git hash-object <path>
REVIEWED_WHILE_DIRTY = {
    "6bc27451d42bd0790bef86c01d8bd2e0a7ac872b":
        "sessions.py: prewarm and background import. Warms the same index the "
        "request path builds, so it changes when the work happens, not what "
        "comes back",
    "a143b40a8f34b2995db0ff88ba207da41fb74af6":
        "ui_tools.py: SHOW_SCENE_INPUT_SCHEMA now also accepts object: scopes. "
        "A widening, not the rename it was first reported as, and it lands on "
        "the capability behind task_mtbbxly4_nalwdf. RESOLVE_INPUT_SCHEMA is "
        "untouched. Cannot be committed alone: the pattern it imports lives in "
        "an uncommitted shower3d_scope.py and an untracked test reads it too",
    "4278c2b2fc496a9b3cc6205e4b39f6ca6056b5a3":
        "tool_invoke.py: invoke_capability became a wrapper around an _impl. "
        "It is on the resolve path but delegates and returns the result "
        "untouched, reading only value.error to log it",
}
REVIEWED_ON = "2026-08-27"


def check_the_answers_would_survive_a_clean_checkout() -> None:
    """Name the files under test that only exist in someone's working tree.

    The bridge imports the checkout, not the commit, and several people edit
    that checkout at once, so a verdict from here is a verdict about one tree
    at one moment. This says which of the files it rests on differ from the
    commit, so it can be quoted with that scope rather than as a claim about
    the branch.

    Which way the difference cuts is not something this can tell you, and it
    does not guess. Uncommitted work on this project has more often been a fix
    on its way in than a mess on its way out -- the branch has been measured
    redder than the tree -- so reading a dirty file as a reason to distrust a
    green run would be as wrong as ignoring it. What is reportable is the
    difference; what it means needs someone to read the diff.

    The commit and the edit count are printed together as the first line of
    every run, so that a report quoting this matrix can carry the fingerprint
    of the tree it actually ran on. Copying it by hand invites quoting one run
    and pasting the fingerprint of another.
    """

    root = Path(__file__).resolve().parents[2]
    dirty = [
        path for path in WATCHED_SOURCES
        if subprocess.run(
            ["git", "diff", "--quiet", "HEAD", "--", path],
            cwd=root, capture_output=True, check=False,
        ).returncode == 1
    ]
    # The wider number is context for the narrow one. Five clean modules in a
    # tree with fifty edits in flight is a different claim from five clean
    # modules in a tree with none, because the next thing to be edited is more
    # likely to be one of them.
    tracked = subprocess.run(
        ["git", "status", "--short"], cwd=root,
        capture_output=True, text=True, check=False,
    ).stdout.splitlines()
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=root,
        capture_output=True, text=True, check=False,
    ).stdout.strip() or "unknown"
    print(f"ran on {head} plus {len(tracked)} uncommitted changes in the tree")
    if dirty:
        print(
            "NOTE: results below are about this tree, not the branch. These "
            "differ from the commit and nobody has said which way -- read the "
            f"diff before quoting the verdict either way: {', '.join(dirty)}"
        )
        for path in dirty:
            blob = subprocess.run(
                ["git", "hash-object", path], cwd=root,
                capture_output=True, text=True, check=False,
            ).stdout.strip()
            note = REVIEWED_WHILE_DIRTY.get(blob)
            if note:
                print(f"      read on {REVIEWED_ON} -- {note}")
            else:
                print(
                    f"      {path} has changed since it was last read, or was "
                    f"never read. Whatever was concluded about it before is "
                    f"about different bytes and does not carry over"
                )
    else:
        print(
            "the code under test is committed, so a clean checkout of that "
            "commit would answer the same"
        )


def check_the_service_is_running_this_code() -> None:
    """Say so when the process answering is older than the code being tested.

    Python does not reload a module because someone saved it, so a fix can be
    committed, reviewed and read as landed while the bridge keeps serving the
    version it imported at boot. Every case then reports the old behaviour and
    reads as the fix not working. That has now cost several people a round of
    reasoning each, always ending at the same answer.

    Timestamps, not content: the point is to notice the gap, and the boot time
    against a file's mtime shows it without needing to know what changed.
    """

    handle = RUNTIME_DIR / "desktop-bridge.json"
    try:
        with open(handle, encoding="utf-8") as source:
            pid = int(json.load(source).get("pid") or 0)
    except (OSError, ValueError, TypeError):
        print("note: no bridge pid on file, cannot tell how old the running code is")
        return
    started = subprocess.run(
        ["ps", "-o", "lstart=", "-p", str(pid)],
        # ps prints the weekday and month in the caller's language; the parse
        # below only knows English.
        capture_output=True, text=True, check=False, env={**os.environ, "LC_ALL": "C"},
    ).stdout.strip()
    if not started:
        print(f"note: bridge pid {pid} is not running, so this run may be hitting something else")
        return
    try:
        boot = datetime.strptime(started, "%a %b %d %H:%M:%S %Y").timestamp()
    except ValueError:
        print(f"note: could not read the bridge's start time ({started!r})")
        return
    watched = [
        Path(__file__).resolve().parents[2] / "cdm_ir/vnext/selection_resolve.py",
        Path(__file__).resolve().parents[2] / "cdm_ir/vnext/desktop_bridge/sessions.py",
        Path(__file__).resolve().parents[2] / "cdm_ir/vnext/desktop_bridge/pick_context.py",
    ]
    stale = [
        f"{path.name} saved {datetime.fromtimestamp(path.stat().st_mtime):%H:%M:%S}"
        for path in watched
        if path.is_file() and path.stat().st_mtime > boot
    ]
    if stale:
        print(
            f"WARNING: bridge pid {pid} booted {datetime.fromtimestamp(boot):%H:%M:%S} and has "
            f"not read {', '.join(stale)}.\n"
            f"         Failures below may be the old code answering. Restart the bridge "
            f"before reading this run as a verdict on anything."
        )


def check_bboxes_sit_on_their_axis() -> None:
    """A picked box that misses its own axis quietly tests a different line.

    Every bbox here is a straight segment, so the coordinate the axis is
    located by must be constant across the box and equal to the axis position.
    Getting this wrong does not raise anywhere; it just answers about the
    neighbour the stray box happened to cross.
    """

    wrong = []
    for handle, box in BBOX.items():
        axis = AXES[handle]
        low, high = (box[0], box[2]) if axis["position_key"] == "x" else (box[1], box[3])
        if abs(low - high) > POSITION_TOLERANCE_MM:
            wrong.append(f"{handle}: box is not flat on {axis['position_key']} ({low} vs {high})")
        elif abs(low - axis["position"]) > POSITION_TOLERANCE_MM:
            wrong.append(
                f"{handle}: box sits at {axis['position_key']}={low} but axis "
                f"{axis['label']} is at {axis['position']}"
            )
    if wrong:
        raise SystemExit(
            "the picked-geometry table does not match the axes it names, so every "
            "bbox case would silently test the wrong line:\n  " + "\n  ".join(wrong)
        )


def run(cases: list[Case]) -> list[dict[str, Any]]:
    # A pass is one sample. Cases that read the same answer share it within a
    # pass and must not carry it into the next one, or --repeat would report
    # one turn N times and call it a stability count.
    reset_shared_turns()
    rows: list[dict[str, Any]] = []
    for case_id, layer, title, func in cases:
        started = time.monotonic()
        try:
            detail, verdict = func(), "PASS"
        except Skip as error:
            detail, verdict = str(error), "SKIP"
        except Observation as error:
            detail, verdict = str(error), "WATCH"
        except AssertionError as error:
            detail, verdict = str(error), "FAIL"
        except Exception as error:  # transport, timeout, malformed payload
            detail, verdict = f"{type(error).__name__}: {error}", "ERROR"
        elapsed = time.monotonic() - started
        rows.append({
            "id": case_id, "layer": layer, "title": title,
            "verdict": verdict, "detail": detail, "seconds": round(elapsed, 2),
        })
        print(f"[{verdict:5s}] {case_id} {title}\n        {detail}", flush=True)
        if case_id in STABILITY:
            print(f"        known {STABILITY[case_id]}", flush=True)
    return rows


def report_stability(cases: list[Case], rows: list[dict[str, Any]], repeat: int) -> None:
    """Say how often each case passed, and name the ones that changed their mind.

    A case that is green four times out of five is not a passing case and not
    a failing one; treating it as either is how a coin-flip gets recorded as a
    baseline. The distinct failure messages come along because two different
    faults under one case id are two different owners.
    """

    print(f"\nstability over {repeat} runs:")
    for case_id, _layer, title, _func in cases:
        mine = [r for r in rows if r["id"] == case_id]
        passed = sum(1 for r in mine if r["verdict"] == "PASS")
        reasons = sorted({r["detail"].split("||")[0].strip() for r in mine if r["verdict"] != "PASS"})
        if passed not in (0, len(mine)):
            shape = "INTERMITTENT"
        elif len(mine) < 3:
            # Two of the same verdict is not evidence of anything; a case that
            # flips one run in three would show this face most of the time.
            shape = "all passed, too few runs to call it" if passed else "all failed, too few runs to call it"
        else:
            shape = "stable pass" if passed else "stable fail"
        print(f"  {case_id} {passed}/{len(mine)} {shape}  {title}")
        for reason in reasons:
            print(f"      when it did not: {reason[:200]}")


def restore_on_a_polite_kill() -> None:
    """Turn the catchable kills into an exception, so the restore still runs.

    A finally clause already covers a crash and a Ctrl-C. It misses the two
    ways a run this long actually ends early -- a `kill`, and the terminal it
    was started from going away -- because both default to dying on the spot,
    leaving the last fixture pick in a slot the whole desktop reads. SIGKILL
    stays uncatchable; a run ended that way still needs the slot cleared by
    hand, or by the entry check in the next run.
    """

    def bail(signum: int, _frame: Any) -> None:
        raise SystemExit(f"stopped by signal {signum}")

    for name in ("SIGTERM", "SIGHUP"):
        number = getattr(signal, name, None)
        if number is not None:
            signal.signal(number, bail)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dialogue", action="store_true",
                        help="also run the slow session-level cases")
    parser.add_argument("--only", default="",
                        help="comma-separated case ids, e.g. R01,R18")
    parser.add_argument("--json", default="",
                        help="write the full result table to this path")
    parser.add_argument("--repeat", type=int, default=1, metavar="N",
                        help="run the selected cases N times and report how often "
                             "each one passed; the only way to tell an intermittent "
                             "case from a fixed one")
    args = parser.parse_args()
    if args.repeat < 1:
        raise SystemExit("--repeat needs a positive count")

    preflight()
    cases = list(RESOLVE_CASES) + (list(DIALOGUE_CASES) if args.dialogue else [])
    if args.only:
        wanted = {c.strip().upper() for c in args.only.split(",") if c.strip()}
        cases = [c for c in cases if c[0] in wanted]
        if not cases:
            raise SystemExit(f"--only {args.only!r} matched no case")

    # Taken before the first case writes, put back in the finally below. Both
    # the resolve cases from R26 on and every dialogue case set the pick, so
    # there is no selection of cases that leaves the slot alone.
    restore_on_a_polite_kill()
    entry_state = take_ui_state()
    try:
        return report(cases, run_all(cases, args), args)
    finally:
        put_ui_state_back(entry_state)


def run_all(cases: list[Case], args: argparse.Namespace) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for attempt in range(1, args.repeat + 1):
        if args.repeat > 1:
            print(f"\n----- run {attempt} of {args.repeat} -----", flush=True)
        for row in run(cases):
            rows.append({**row, "run": attempt} if args.repeat > 1 else row)
    return rows


def report(cases: list[Case], rows: list[dict[str, Any]], args: argparse.Namespace) -> int:
    tally: dict[str, int] = {}
    for row in rows:
        tally[row["verdict"]] = tally.get(row["verdict"], 0) + 1
    print("\n" + "=" * 72)
    print("  ".join(f"{k}={v}" for k, v in sorted(tally.items())))
    if args.repeat > 1:
        report_stability(cases, rows, args.repeat)
    failed = [r for r in rows if r["verdict"] in {"FAIL", "ERROR"}]
    if failed:
        print("\nfailing cases:")
        for row in failed:
            run_of = f" (run {row['run']})" if "run" in row else ""
            print(f"  {row['id']}{run_of} [{row['layer']}] {row['title']}")
            print(f"      {row['detail']}")
    watched = [r for r in rows if r["verdict"] == "WATCH"]
    if watched:
        print("\nobservations (tracked, not gating this round):")
        for row in watched:
            print(f"  {row['id']} [{row['layer']}] {row['title']}")
            print(f"      {row['detail']}")
    skipped = [r for r in rows if r["verdict"] == "SKIP"]
    if skipped:
        print(
            f"\n{len(skipped)} case(s) never ran; this run does not clear them:"
        )
        for row in skipped:
            print(f"  {row['id']} [{row['layer']}] {row['title']}")
            print(f"      {row['detail']}")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as handle:
            json.dump({"cases": rows, "tally": tally}, handle, ensure_ascii=False, indent=2)
        print(f"\nwrote {args.json}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
