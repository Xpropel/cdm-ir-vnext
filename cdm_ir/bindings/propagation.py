"""Pile type-candidate invariant propagation (bindings Main Chain B).

Fields that are equal across every remaining type candidate are kept as
``resolved_invariant``. Fields that differ stay ``ambiguous`` with alternatives.
An unmarked instance never receives ``identity.pile_mark`` (no invented ZH1/ZH2).
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from cdm_ir.bindings.models import SlotResolution, SlotValue

INSTANCE_TYPE_NOT_IDENTIFIED = "INSTANCE_TYPE_NOT_IDENTIFIED"
INVARIANT_PROPAGATED = "INVARIANT_PROPAGATED"
HEAD_MINUS_LENGTH = "head_minus_length"

DEFAULT_SLOTS = (
    "identity.pile_mark",
    "profile.section",
    "vertical.head_elevation",
    "vertical.length",
    "vertical.toe_elevation",
    "material.concrete_grade",
)


__all__ = [
    "DEFAULT_SLOTS",
    "HEAD_MINUS_LENGTH",
    "INSTANCE_TYPE_NOT_IDENTIFIED",
    "INVARIANT_PROPAGATED",
    "SlotResolution",
    "SlotValue",
    "derive_toe",
    "propagate_type_invariants",
]


def derive_toe(*, head: Any, length: Any) -> float | None:
    """Return ``head - length`` when both elevations/lengths are known."""

    head_m = _as_float(head)
    length_m = _as_float(length)
    if head_m is None or length_m is None:
        return None
    return head_m - length_m


def propagate_type_invariants(
    *,
    instance_id: str,
    type_candidates: Sequence[Mapping[str, Any]],
    adopted_mark: str | None = None,
) -> dict[str, Any]:
    """Propagate invariant type fields onto one instance without inventing identity."""

    adopted = _mark(adopted_mark)
    working = [_normalize_candidate(item) for item in type_candidates]
    unique_adopted = False
    if adopted is not None:
        matched = [item for item in working if item["pile_mark"] == adopted]
        if len(matched) == 1:
            working = matched
            unique_adopted = True
        elif not matched:
            working = []
        else:
            working = matched

    type_refs = [item["type_ref"] for item in working if item["type_ref"]]
    if not working:
        slots = {
            slot: _resolution(
                slot,
                status="missing",
                reason_code=INSTANCE_TYPE_NOT_IDENTIFIED,
            )
            for slot in DEFAULT_SLOTS
        }
        return _record(instance_id, "missing", type_refs, slots)

    if unique_adopted:
        slots = _direct_slots(working[0], adopted_mark=adopted)
        return _record(instance_id, "resolved", type_refs, slots)

    slots = _multi_or_unmarked_slots(working, adopted_mark=adopted)
    return _record(instance_id, "ambiguous", type_refs, slots)


def _direct_slots(
    candidate: Mapping[str, Any],
    *,
    adopted_mark: str,
) -> dict[str, SlotResolution]:
    evidence = candidate["evidence_refs"]
    slots: dict[str, SlotResolution] = {}
    for slot in DEFAULT_SLOTS:
        if slot == "identity.pile_mark":
            slots[slot] = _resolution(
                slot,
                status="resolved_direct",
                value=adopted_mark,
                evidence_refs=evidence,
            )
            continue
        value, derivation = _candidate_slot(candidate, slot)
        if value is None:
            slots[slot] = _resolution(
                slot,
                status="missing",
                reason_code=INSTANCE_TYPE_NOT_IDENTIFIED,
                evidence_refs=evidence,
            )
            continue
        slots[slot] = _resolution(
            slot,
            status="resolved_derived" if derivation else "resolved_direct",
            value=value,
            evidence_refs=evidence,
            derivation=derivation,
        )
    return slots


def _multi_or_unmarked_slots(
    candidates: Sequence[Mapping[str, Any]],
    *,
    adopted_mark: str | None,
) -> dict[str, SlotResolution]:
    slots: dict[str, SlotResolution] = {}
    length_value, _, length_status = _cluster_field(candidates, "vertical.length")
    head_entries = [_candidate_slot(item, "vertical.head_elevation") for item in candidates]

    for slot in DEFAULT_SLOTS:
        if slot == "identity.pile_mark":
            slots[slot] = _identity_slot(candidates, adopted_mark=adopted_mark)
            continue
        if slot == "vertical.toe_elevation":
            slots[slot] = _toe_slot(
                candidates,
                length_value=length_value,
                length_status=length_status,
                heads=head_entries,
            )
            continue

        entries = [_candidate_slot(item, slot) for item in candidates]
        slots[slot] = _field_resolution(slot, candidates, entries)
    return slots


def _identity_slot(
    candidates: Sequence[Mapping[str, Any]],
    *,
    adopted_mark: str | None,
) -> SlotResolution:
    evidence = _union_refs(item["evidence_refs"] for item in candidates)
    if adopted_mark is not None:
        return _resolution(
            "identity.pile_mark",
            status="resolved_direct",
            value=adopted_mark,
            evidence_refs=evidence,
        )
    alternatives = tuple(
        SlotValue(
            value=item["pile_mark"],
            type_ref=item["type_ref"],
            evidence_refs=item["evidence_refs"],
        )
        for item in candidates
        if item["pile_mark"] is not None
    )
    if not alternatives:
        return _resolution(
            "identity.pile_mark",
            status="missing",
            reason_code=INSTANCE_TYPE_NOT_IDENTIFIED,
            evidence_refs=evidence,
        )
    return _resolution(
        "identity.pile_mark",
        status="ambiguous",
        alternatives=alternatives,
        evidence_refs=evidence,
        reason_code=INSTANCE_TYPE_NOT_IDENTIFIED,
    )


def _toe_slot(
    candidates: Sequence[Mapping[str, Any]],
    *,
    length_value: Any,
    length_status: str,
    heads: Sequence[tuple[Any, str | None]],
) -> SlotResolution:
    entries: list[tuple[Any, str | None]] = []
    for item, (head, _) in zip(candidates, heads):
        explicit, derivation = _candidate_slot(item, "vertical.toe_elevation")
        if explicit is not None and derivation is None:
            entries.append((explicit, None))
            continue
        length = item["pile_length_m"]
        if length is None and length_status == "resolved_invariant":
            length = length_value
        derived = derive_toe(head=head, length=length)
        entries.append((derived, HEAD_MINUS_LENGTH if derived is not None else None))
    return _field_resolution("vertical.toe_elevation", candidates, entries)


def _field_resolution(
    slot: str,
    candidates: Sequence[Mapping[str, Any]],
    entries: Sequence[tuple[Any, str | None]],
) -> SlotResolution:
    values = [value for value, _ in entries]
    evidence = _union_refs(item["evidence_refs"] for item in candidates)
    if all(value is None for value in values):
        return _resolution(
            slot,
            status="missing",
            reason_code=INSTANCE_TYPE_NOT_IDENTIFIED,
            evidence_refs=evidence,
        )
    if _all_equal(values):
        derivation = next(
            (item for item in (derivation for _, derivation in entries) if item),
            None,
        )
        return _resolution(
            slot,
            status="resolved_invariant",
            value=values[0],
            evidence_refs=evidence,
            reason_code=INVARIANT_PROPAGATED,
            derivation=derivation,
        )
    alternatives = tuple(
        SlotValue(
            value=value,
            type_ref=candidate["type_ref"],
            evidence_refs=candidate["evidence_refs"],
            derivation=derivation,
        )
        for candidate, (value, derivation) in zip(candidates, entries)
        if value is not None
    )
    return _resolution(
        slot,
        status="ambiguous",
        alternatives=alternatives,
        evidence_refs=evidence,
        reason_code=INSTANCE_TYPE_NOT_IDENTIFIED,
    )


def _cluster_field(
    candidates: Sequence[Mapping[str, Any]],
    slot: str,
) -> tuple[Any, str | None, str]:
    entries = [_candidate_slot(item, slot) for item in candidates]
    values = [value for value, _ in entries]
    if all(value is None for value in values):
        return None, None, "missing"
    if _all_equal(values):
        return values[0], entries[0][1], "resolved_invariant"
    return None, None, "ambiguous"


def _candidate_slot(
    candidate: Mapping[str, Any],
    slot: str,
) -> tuple[Any, str | None]:
    if slot == "identity.pile_mark":
        return candidate["pile_mark"], None
    if slot == "profile.section":
        return candidate["profile"], None
    if slot == "vertical.head_elevation":
        return candidate["head_elevation_m"], None
    if slot == "vertical.length":
        return candidate["pile_length_m"], None
    if slot == "material.concrete_grade":
        return candidate["material"], None
    if slot == "vertical.toe_elevation":
        explicit = candidate["toe_elevation_m"]
        if explicit is not None:
            return explicit, None
        derived = derive_toe(
            head=candidate["head_elevation_m"],
            length=candidate["pile_length_m"],
        )
        if derived is None:
            return None, None
        return derived, HEAD_MINUS_LENGTH
    return None, None


def _normalize_candidate(raw: Mapping[str, Any]) -> dict[str, Any]:
    type_ref = raw.get("type_ref")
    return {
        "type_ref": str(type_ref) if type_ref else None,
        "pile_mark": _mark(raw.get("pile_mark")),
        "profile": _profile_section(raw.get("profile")),
        "pile_length_m": _as_float(raw.get("pile_length_m")),
        "head_elevation_m": _as_float(raw.get("head_elevation_m")),
        "toe_elevation_m": _as_float(raw.get("toe_elevation_m")),
        "material": _material_grade(raw.get("material")),
        "evidence_refs": _refs(raw.get("evidence_refs")),
    }


def _profile_section(profile: Any) -> Any:
    if isinstance(profile, Mapping):
        for key in ("section", "kind", "designation", "name"):
            if profile.get(key) not in (None, ""):
                return profile.get(key)
    return profile


def _material_grade(material: Any) -> Any:
    if isinstance(material, Mapping):
        for key in ("concrete_grade", "strength_grade", "grade"):
            if material.get(key) not in (None, ""):
                return material.get(key)
    return material


def _resolution(
    slot: str,
    *,
    status: str,
    value: Any = None,
    alternatives: tuple[SlotValue, ...] = (),
    evidence_refs: tuple[str, ...] = (),
    reason_code: str | None = None,
    derivation: str | None = None,
) -> SlotResolution:
    return SlotResolution(
        slot=slot,
        status=status,
        value=value,
        alternatives=alternatives,
        evidence_refs=evidence_refs,
        reason_code=reason_code,
        derivation=derivation,
    )


def _record(
    instance_id: str,
    type_status: str,
    type_refs: Sequence[str],
    slots: Mapping[str, SlotResolution],
) -> dict[str, Any]:
    return {
        "instance_id": instance_id,
        "type_status": type_status,
        "type_candidates": list(type_refs),
        "slots": {
            name: slot.to_record() if hasattr(slot, "to_record") else dict(slot)
            for name, slot in slots.items()
        },
    }


def _all_equal(values: Sequence[Any]) -> bool:
    if not values:
        return True
    first = values[0]
    return all(_values_equal(first, item) for item in values[1:])


def _values_equal(left: Any, right: Any) -> bool:
    if left is None and right is None:
        return True
    if left is None or right is None:
        return False
    left_n = _as_float(left) if not isinstance(left, bool) else None
    right_n = _as_float(right) if not isinstance(right, bool) else None
    if left_n is not None and right_n is not None and not isinstance(left, str) and not isinstance(right, str):
        return abs(left_n - right_n) <= 1e-9
    return left == right


def _as_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return float(text)
        except ValueError:
            return None
    return None


def _mark(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _refs(values: Any) -> tuple[str, ...]:
    if not values:
        return ()
    seen: list[str] = []
    for item in values:
        text = str(item).strip()
        if text and text not in seen:
            seen.append(text)
    return tuple(seen)


def _union_refs(groups: Any) -> tuple[str, ...]:
    seen: list[str] = []
    for group in groups:
        for item in group or ():
            text = str(item).strip()
            if text and text not in seen:
                seen.append(text)
    return tuple(seen)
