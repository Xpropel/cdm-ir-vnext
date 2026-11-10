"""Deterministic grammar for common structural reinforcement annotations."""

from __future__ import annotations

import hashlib
import re
from typing import Iterable

from .models import (
    RebarDirection,
    RebarParseResult,
    RebarPosition,
    RebarRole,
    RebarSpec,
)
from .normalization import grade_name, normalize_cad_rebar_text


_BAR_ATOM_RE = re.compile(
    r"(?P<count>\d{1,3})(?:根)?(?P<grade>[ABCDU])(?P<diameter>\d{1,3})"
)
_STIRRUP_RE = re.compile(
    r"(?P<grade>[ABCDU])(?P<diameter>\d{1,3})"
    r"@(?P<dense>\d{1,4})(?:/(?P<normal>\d{1,4}))?"
    r"(?:\((?P<legs>\d{1,2})\))?"
)
_SIDE_RE = re.compile(
    r"(?P<kind>[GN])(?P<count>\d{1,3})(?P<grade>[ABCDU])(?P<diameter>\d{1,3})"
)
_LAYER_SUFFIX_RE = re.compile(r"^(?P<body>.+?)\s+(?P<layers>\d+(?:/\d+)+)$")
_SEGMENT_SPLIT_RE = re.compile(r"(?:\\[Pp]|[;；])")

_PREFIXES: tuple[tuple[re.Pattern[str], str, str], ...] = (
    (re.compile(r"^(?:X向|X方向|X:)", re.I), "direction", "x"),
    (re.compile(r"^(?:Y向|Y方向|Y:)", re.I), "direction", "y"),
    (re.compile(r"^(?:双向|双层双向)"), "direction", "both"),
    (re.compile(r"^(?:水平向|水平筋|水平钢筋)"), "direction", "horizontal"),
    (re.compile(r"^(?:竖向|竖向筋|竖向钢筋)"), "direction", "vertical"),
    (re.compile(r"^(?:T:|上部钢筋|上部筋|上筋|板面筋|面筋|板面)"), "position", "top"),
    (re.compile(r"^(?:B:|下部钢筋|下部筋|下筋|板底筋|底筋|板底)"), "position", "bottom"),
    (re.compile(r"^(?:左支座筋|左支座)"), "position", "left_support"),
    (re.compile(r"^(?:右支座筋|右支座)"), "position", "right_support"),
    (re.compile(r"^(?:支座负筋|支座筋|支座)"), "position", "support"),
    (re.compile(r"^(?:跨中筋|跨中)"), "position", "midspan"),
    (re.compile(r"^(?:内侧筋|内侧)"), "position", "inner"),
    (re.compile(r"^(?:外侧筋|外侧)"), "position", "outer"),
    (re.compile(r"^(?:纵向受力钢筋|纵向钢筋|纵筋|主筋)[:=]?"), "role", "longitudinal"),
    (re.compile(r"^(?:箍筋)[:=]?"), "role", "stirrup"),
    (re.compile(r"^(?:构造钢筋|构造筋)[:=]?"), "role", "construction_side"),
    (re.compile(r"^(?:抗扭钢筋|受扭钢筋|抗扭筋|受扭筋)[:=]?"), "role", "torsion_side"),
    (re.compile(r"^(?:架立钢筋|架立筋)[:=]?"), "role", "erection"),
    (re.compile(r"^(?:分布钢筋|分布筋)[:=]?"), "role", "distribution"),
    (re.compile(r"^(?:负钢筋|负筋)[:=]?"), "role", "negative"),
    (re.compile(r"^(?:附加钢筋|附加筋)[:=]?"), "role", "additional"),
    (re.compile(r"^(?:拉结筋|拉筋)[:=]?"), "role", "tie"),
)


def parse_rebar_text(
    value: str,
    *,
    role_hint: RebarRole = "unknown",
    position_hint: RebarPosition = "unknown",
    direction_hint: RebarDirection = "unknown",
) -> RebarParseResult:
    """Parse every semicolon-delimited segment without partial segment adoption.

    A segment is either fully represented by one or more :class:`RebarSpec` values,
    or its original text is copied to ``unparsed_segments``.  This rule prevents a
    valid-looking prefix such as ``4Φ25`` from hiding an unsupported suffix.
    """

    raw_text = str(value or "")
    normalized = normalize_cad_rebar_text(raw_text, keep_spaces=True)
    raw_segments = [part.strip() for part in _SEGMENT_SPLIT_RE.split(raw_text)]
    normalized_segments = [part.strip() for part in normalized.split(";")]
    specs: list[RebarSpec] = []
    unparsed: list[str] = []
    for index, segment in enumerate(normalized_segments):
        if not segment:
            continue
        raw_segment = (
            raw_segments[index]
            if index < len(raw_segments) and raw_segments[index]
            else segment
        )
        parsed = _parse_segment(
            raw_segment,
            segment,
            role_hint=role_hint,
            position_hint=position_hint,
            direction_hint=direction_hint,
        )
        if parsed is None:
            unparsed.append(raw_segment)
        else:
            specs.extend(parsed)
    if not normalized_segments and raw_text.strip():
        unparsed.append(raw_text.strip())
    return RebarParseResult(
        raw_text=raw_text,
        normalized_text=normalized,
        specs=tuple(specs),
        unparsed_segments=tuple(unparsed),
    )


def parse_rebar_texts(
    values: Iterable[str],
    *,
    role_hint: RebarRole = "unknown",
    position_hint: RebarPosition = "unknown",
    direction_hint: RebarDirection = "unknown",
) -> tuple[RebarParseResult, ...]:
    return tuple(
        parse_rebar_text(
            value,
            role_hint=role_hint,
            position_hint=position_hint,
            direction_hint=direction_hint,
        )
        for value in values
    )


def _parse_segment(
    raw_segment: str,
    normalized_segment: str,
    *,
    role_hint: RebarRole,
    position_hint: RebarPosition,
    direction_hint: RebarDirection,
) -> tuple[RebarSpec, ...] | None:
    body, role, position, direction = _consume_prefixes(
        normalized_segment,
        role=role_hint,
        position=position_hint,
        direction=direction_hint,
    )
    body = body.strip()
    if not body:
        return None
    group_id = _group_id(normalized_segment)

    stirrup = _STIRRUP_RE.fullmatch(body)
    if stirrup is not None:
        dense = int(stirrup.group("dense"))
        normal = _int_or_none(stirrup.group("normal"))
        spacing_role: RebarRole = (
            role
            if role != "unknown"
            else (
                "longitudinal"
                if position != "unknown" or direction != "unknown"
                else ("stirrup" if normal is not None or stirrup.group("legs") else "unknown")
            )
        )
        spec = RebarSpec(
            raw_text=raw_segment,
            normalized_text=normalized_segment,
            grade=grade_name(stirrup.group("grade")),
            diameter_mm=int(stirrup.group("diameter")),
            spacing_mm=dense if normal is None else None,
            spacing_dense_mm=dense if normal is not None else None,
            spacing_normal_mm=normal,
            legs=_int_or_none(stirrup.group("legs")),
            role=spacing_role,
            position=position,
            direction=direction,
            group_id=group_id,
        )
        return (spec,) if _valid_spec(spec) else None

    side = _SIDE_RE.fullmatch(body)
    if side is not None:
        kind = side.group("kind")
        spec = RebarSpec(
            raw_text=raw_segment,
            normalized_text=normalized_segment,
            grade=grade_name(side.group("grade")),
            count=int(side.group("count")),
            diameter_mm=int(side.group("diameter")),
            role="construction_side" if kind == "G" else "torsion_side",
            position="side",
            direction=direction,
            group_id=group_id,
        )
        return (spec,) if _valid_spec(spec) else None

    layers: tuple[int, ...] = ()
    layer_match = _LAYER_SUFFIX_RE.fullmatch(body)
    if layer_match is not None:
        body = layer_match.group("body").strip()
        layers = tuple(int(value) for value in layer_match.group("layers").split("/"))

    atoms = _split_plus(body)
    if not atoms:
        return None
    result: list[RebarSpec] = []
    for atom in atoms:
        atom_role = role
        token = atom.strip()
        if token.startswith("(") and token.endswith(")"):
            token = token[1:-1].strip()
            atom_role = "erection"
        match = _BAR_ATOM_RE.fullmatch(token)
        if match is None:
            return None
        count = int(match.group("count"))
        if layers and len(atoms) != 1:
            return None
        if layers and sum(layers) != count:
            return None
        effective_role: RebarRole = (
            atom_role if atom_role != "unknown" else "longitudinal"
        )
        spec = RebarSpec(
            raw_text=raw_segment,
            normalized_text=normalized_segment,
            grade=grade_name(match.group("grade")),
            count=count,
            diameter_mm=int(match.group("diameter")),
            layers=layers,
            rank=1 if len(atoms) > 1 else None,
            role=effective_role,
            position=position,
            direction=direction,
            group_id=group_id,
        )
        if not _valid_spec(spec):
            return None
        result.append(spec)
    return tuple(result)


def _consume_prefixes(
    text: str,
    *,
    role: RebarRole,
    position: RebarPosition,
    direction: RebarDirection,
) -> tuple[str, RebarRole, RebarPosition, RebarDirection]:
    body = text.strip()
    while body:
        consumed = False
        for pattern, field, value in _PREFIXES:
            match = pattern.match(body)
            if match is None:
                continue
            body = body[match.end() :].lstrip(" :=")
            if field == "role":
                role = value  # type: ignore[assignment]
            elif field == "position":
                position = value  # type: ignore[assignment]
            else:
                direction = value  # type: ignore[assignment]
            consumed = True
            break
        if not consumed:
            break
    return body, role, position, direction


def _split_plus(value: str) -> tuple[str, ...]:
    parts: list[str] = []
    start = 0
    depth = 0
    for index, character in enumerate(value):
        if character == "(":
            depth += 1
        elif character == ")":
            depth -= 1
            if depth < 0:
                return ()
        elif character == "+" and depth == 0:
            part = value[start:index].strip()
            if not part:
                return ()
            parts.append(part)
            start = index + 1
    if depth != 0:
        return ()
    part = value[start:].strip()
    if not part:
        return ()
    parts.append(part)
    return tuple(parts)


def _valid_spec(spec: RebarSpec) -> bool:
    if spec.diameter_mm <= 0:
        return False
    if spec.count is not None and spec.count <= 0:
        return False
    if spec.spacing_mm is not None and spec.spacing_mm <= 0:
        return False
    if spec.spacing_dense_mm is not None and spec.spacing_dense_mm <= 0:
        return False
    if spec.spacing_normal_mm is not None and spec.spacing_normal_mm <= 0:
        return False
    if spec.legs is not None and spec.legs <= 0:
        return False
    return True


def _group_id(value: str) -> str:
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]
    return f"rebar-group:{digest}"


def _int_or_none(value: str | None) -> int | None:
    return int(value) if value is not None else None


__all__ = ["parse_rebar_text", "parse_rebar_texts"]
