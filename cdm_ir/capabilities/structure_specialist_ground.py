"""Publish P0-P2 drawing candidates for model review and deterministic checks.

The compiler projection remains the complete candidate ledger.  This bridge
publishes every contract-valid drawing candidate, including low-confidence and
unresolved records, so a reviewing model can inspect the complete parsed data.
The confidence/evidence gate survives only as explicit decision-eligibility
metadata; it never hides a valid drawing candidate from model review.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any

from cdm_ir.disciplines.structure.extractors.contracts import (
    CANDIDATE_SCHEMA_VERSION,
    DETERMINISTIC_CONFIDENCE_THRESHOLD,
    canonical_property,
    validate_candidate,
    validate_coverage,
)
from cdm_ir.kernel.contracts import RecordScope, canonical_hash, stable_id


CAPABILITY_ID = "extract.structure_specialist_ground"
# The result goes to the model whole, with every listed ref in it three times;
# all published facts stay queryable in Ground. The refs listed are the ones
# admission takes from a result: the first 50 in sorted order
# (harness.admission.EMITTED_REF_LIMIT).
LISTED_FACT_REFS = 50


def make_structure_specialist_ground_executor(intake_port: Any):
    def execute_structure_specialist_ground(
        parameters: Mapping[str, Any], context: Any,
    ) -> dict[str, Any]:
        if parameters:
            return {
                "emitted_fact_refs": [],
                "warnings": ["closed_input_rejects_parameters"],
                "count": 0,
                "written_count": 0,
                "reused_count": 0,
            }
        writer = getattr(context, "writer", None)
        if writer is None:
            raise RuntimeError(f"Ground writer is absent for {CAPABILITY_ID}")
        scope = _context_scope(context)
        if scope is None:
            raise RuntimeError("Ground scope is absent")
        payload = dict(intake_port.structure_specialist_projection() or {})
        revision_hash = str(payload.get("revision_hash") or "").strip()
        if not revision_hash:
            revision_hash = canonical_hash({"specialist_projection": "absent"})

        visible: list[dict[str, Any]] = []
        rejected = Counter()
        source_candidates = list(payload.get("candidates") or ())
        for raw in source_candidates:
            if not isinstance(raw, Mapping):
                rejected["not_an_object"] += 1
                continue
            candidate = dict(raw)
            visibility_reasons = _model_visibility_reasons(candidate) or _not_project_fact_reasons(candidate)
            if visibility_reasons:
                rejected.update(visibility_reasons)
                continue
            decision_reasons = list(_publication_reasons(candidate))
            original_property = str(candidate.get("property") or "")
            canonical = canonical_property(original_property)
            if canonical != original_property:
                candidate["source_property"] = original_property
                candidate["property"] = canonical
            visible.append({
                "candidate": candidate,
                "decision_reasons": decision_reasons,
            })

        visible = _deduplicate_model_candidates(
            scope.project_ref, visible, rejected=rejected,
        )
        pending: list[dict[str, Any]] = []
        active_keys: set[str] = set()
        for item in visible:
            candidate = item["candidate"]
            stable_key = str(item["stable_key"])
            decision_reasons = list(dict.fromkeys(item["decision_reasons"]))
            active_keys.add(stable_key)
            source = candidate.get("source") if isinstance(candidate.get("source"), Mapping) else {}
            candidate_scope = _candidate_scope(scope.project_ref, candidate)
            pending.append({
                "stable_key": stable_key,
                "scope": candidate_scope,
                "fact_kind": "structure_extraction_candidate",
                "value": {
                    "publication_status": "active",
                    "model_visible": True,
                    "decision_eligible": not decision_reasons,
                    "decision_eligibility_reasons": decision_reasons,
                    "review_route": (
                        "deterministic_or_model"
                        if not decision_reasons
                        else "model_review_required"
                    ),
                    "candidate": candidate,
                    "text": candidate.get("raw_text"),
                    "property": candidate.get("property"),
                    "mark": (candidate.get("subject") or {}).get("object_mark"),
                    "drawing_number": source.get("drawing_number"),
                },
                "source_revision_hash": revision_hash,
                "evidence_refs": tuple(source.get("source_refs") or ()),
                "unit": candidate.get("unit"),
            })

        # Append-only stores need an explicit withdrawal revision when a once
        # publishable candidate disappears or becomes unresolved.
        for fact in writer.facts_of_kind("structure_extraction_candidate"):
            if str(getattr(fact, "producer", "")) != CAPABILITY_ID:
                continue
            if fact.stable_key in active_keys:
                continue
            value = fact.value if isinstance(fact.value, Mapping) else {}
            if value.get("publication_status") == "withdrawn":
                continue
            previous = value.get("candidate") if isinstance(value.get("candidate"), Mapping) else {}
            withdrawn = dict(previous)
            unresolved = list(withdrawn.get("unresolved") or ())
            if "publication:withdrawn" not in unresolved:
                unresolved.append("publication:withdrawn")
            withdrawn["unresolved"] = unresolved
            withdrawn_source = (
                withdrawn.get("source")
                if isinstance(withdrawn.get("source"), Mapping)
                else {}
            )
            pending.append({
                "stable_key": fact.stable_key,
                "scope": fact.scope,
                "fact_kind": "structure_extraction_candidate",
                "value": {
                    "publication_status": "withdrawn",
                    "candidate": withdrawn,
                    "withdrawal_reason": "no_longer_passes_publication_gate",
                },
                "source_revision_hash": revision_hash,
                "evidence_refs": tuple(withdrawn_source.get("source_refs") or ()),
                "unit": withdrawn.get("unit"),
            })

        coverage_count = 0
        for raw in payload.get("coverages") or ():
            if not isinstance(raw, Mapping):
                continue
            coverage = dict(raw)
            try:
                validate_coverage(coverage)
            except (TypeError, ValueError):
                rejected["invalid_coverage"] += 1
                continue
            if str(coverage.get("source_role") or "drawing") != "drawing":
                rejected["coverage_not_drawing_authority"] += 1
                continue
            # A project projection is never allowed to upgrade itself to full
            # absence authority during publication.
            coverage["status"] = "partial"
            extractor_id = str(coverage.get("extractor_id") or "")
            pending.append({
                "stable_key": stable_id(
                    "ground.structure-extraction-coverage",
                    scope.project_ref,
                    extractor_id,
                ),
                "scope": RecordScope(
                    project_ref=scope.project_ref,
                    discipline="structure",
                ),
                "fact_kind": "structure_extraction_coverage",
                "value": {
                    "publication_status": "active",
                    "coverage": coverage,
                },
                "source_revision_hash": revision_hash,
                "evidence_refs": tuple(coverage.get("evidence_refs") or ()),
            })
            coverage_count += 1

        written = _append_pending(writer, context, pending)
        emitted = [ref for ref, _reused in written]
        reused_count = sum(bool(reused) for _ref, reused in written)
        withdrawal_count = sum(
            1 for item in pending
            if (item.get("value") or {}).get("publication_status") == "withdrawn"
        )
        warnings = []
        if any(item["decision_reasons"] for item in visible):
            warnings.append(
                "low_confidence_and_unresolved_candidates_published_for_model_review"
            )
        if any(
            rejected.get(reason)
            for reason in (
                "not_an_object",
                "schema_mismatch",
                "contract_invalid",
                "not_drawing_authority",
                "scheme_claim_not_publishable_as_drawing",
            )
        ):
            warnings.append("invalid_or_non_drawing_records_retained_in_projection_only")
        eligible_count = sum(not item["decision_reasons"] for item in visible)
        reason_counts = Counter(rejected)
        for item in visible:
            reason_counts.update(item["decision_reasons"])
        return {
            "emitted_fact_refs": sorted(set(emitted))[:LISTED_FACT_REFS],
            "emitted_fact_ref_count": len(emitted),
            "warnings": warnings,
            "count": len(emitted),
            "written_count": len(emitted) - reused_count,
            "reused_count": reused_count,
            "reused": bool(emitted) and reused_count == len(emitted),
            "parsed_count": len(visible),
            "unresolved_count": len(visible) - eligible_count,
            "reason_counts": dict(sorted(reason_counts.items())),
            "coverage": {
                "status": "partial",
                "projection_candidate_count": len(source_candidates),
                "published_candidate_count": len(visible),
                "model_visible_candidate_count": len(visible),
                "deterministic_eligible_count": eligible_count,
                "published_coverage_count": coverage_count,
                "withdrawal_count": withdrawal_count,
                "confidence_threshold": DETERMINISTIC_CONFIDENCE_THRESHOLD,
            },
        }

    execute_structure_specialist_ground.capability_id = CAPABILITY_ID
    execute_structure_specialist_ground.enabled = True
    return execute_structure_specialist_ground


def _publication_reasons(candidate: Mapping[str, Any]) -> tuple[str, ...]:
    """Reasons a model-visible candidate cannot directly decide a verdict."""

    if candidate.get("schema_version") != CANDIDATE_SCHEMA_VERSION:
        return ("schema_mismatch",)
    try:
        validate_candidate(candidate)
    except (TypeError, ValueError):
        return ("contract_invalid",)
    reasons: list[str] = []
    if str(candidate.get("source_role") or "") != "drawing":
        reasons.append("not_drawing_authority")
    if candidate.get("record_kind") == "claim":
        reasons.append("scheme_claim_not_publishable_as_drawing")
    if candidate.get("unresolved"):
        reasons.append("candidate_unresolved")
    try:
        confidence = float(candidate.get("confidence"))
    except (TypeError, ValueError):
        confidence = 0.0
    if confidence < DETERMINISTIC_CONFIDENCE_THRESHOLD:
        reasons.append("confidence_below_threshold")
    source = candidate.get("source") if isinstance(candidate.get("source"), Mapping) else {}
    if not tuple(source.get("source_refs") or ()):
        reasons.append("source_not_addressable")
    if not (source.get("drawing_id") or source.get("drawing_number")):
        reasons.append("drawing_scope_missing")
    return tuple(dict.fromkeys(reasons))


def _model_visibility_reasons(candidate: Mapping[str, Any]) -> tuple[str, ...]:
    """Only invalid contracts and non-drawing authority are hidden from review."""

    if candidate.get("schema_version") != CANDIDATE_SCHEMA_VERSION:
        return ("schema_mismatch",)
    try:
        validate_candidate(candidate)
    except (TypeError, ValueError):
        return ("contract_invalid",)
    reasons: list[str] = []
    if str(candidate.get("source_role") or "") != "drawing":
        reasons.append("not_drawing_authority")
    if candidate.get("record_kind") == "claim":
        reasons.append("scheme_claim_not_publishable_as_drawing")
    return tuple(dict.fromkeys(reasons))


def _not_project_fact_reasons(candidate: Mapping[str, Any]) -> tuple[str, ...]:
    """A foundation value the drawing does not state about this project: one inside a cited
    standard or atlas title (``22G101-3…(独立基础,条形基础…)``, ``<<…规范>>``), or a level read
    from a drawing title (``基础顶面至标高7.750m柱平面定位图``)."""

    prop = str(candidate.get("property") or "")
    if not prop.startswith("foundation_"):
        return ()
    source = candidate.get("source") if isinstance(candidate.get("source"), Mapping) else {}
    locator = source.get("locator") if isinstance(source.get("locator"), Mapping) else {}
    clause = str(locator.get("clause_text") or "")
    raw_text = str(candidate.get("raw_text") or "")
    value = candidate.get("value") if isinstance(candidate.get("value"), Mapping) else {}
    matched = str(locator.get("matched_text") or value.get("raw") or "").strip()
    text = clause if matched and matched in clause else raw_text
    if matched and _only_cited(text, matched):
        return ("cited_standard_not_project_fact",)
    if prop in _LEVEL_PROPERTIES and _title_segment(raw_text, clause or matched):
        return ("drawing_title_not_project_fact",)
    return ()


_LEVEL_PROPERTIES = frozenset({"foundation_elevation", "foundation_height"})
_BOOK_TITLE_RE = re.compile(r"《[^《》]*》|<<(?:(?!>>).)*>>")
_CITED_HEAD_RE = re.compile(r"(?:详图|图集|规范|规程|标准|规则|规定|\d{2}[A-Z]{1,3}\d{3}(?:-\d+)?)\s*$")
_OPENING = {"(": ")", "（": "）"}
_SENTENCE_MARK_RE = re.compile(r"[，,。;；:：]")
_TITLE_TAIL_RE = re.compile(r"(?:图|表\s*[0-9A-Za-z一二三四五六七八九十]*|大样|详图|构造|示意)\s*$")
_TITLE_MAX_CHARS = 40


def _cited_spans(text: str) -> list[tuple[int, int]]:
    """Book titles, and the bracket that follows a standard's or atlas's name."""

    spans = [match.span() for match in _BOOK_TITLE_RE.finditer(text)]
    for index, char in enumerate(text):
        close = _OPENING.get(char)
        if close is None or not _CITED_HEAD_RE.search(text[:index]):
            continue
        end = text.find(close, index + 1)
        spans.append((index, len(text) if end < 0 else end + 1))
    return spans


def _only_cited(text: str, matched: str) -> bool:
    places = [match.start() for match in re.finditer(re.escape(matched), text)]
    spans = _cited_spans(text)
    return bool(places) and all(
        any(start <= place and place + len(matched) <= end for start, end in spans) for place in places
    )


def _title_segment(raw_text: str, located: str) -> bool:
    """The piece of ``raw_text`` holding ``located`` reads as a drawing title: short, no sentence
    punctuation, ending like ``…平面定位图`` / ``…大样``."""

    for segment in raw_text.split("|"):
        segment = segment.strip()
        if located and located in segment:
            return (
                len(segment) <= _TITLE_MAX_CHARS
                and not _SENTENCE_MARK_RE.search(segment)
                and bool(_TITLE_TAIL_RE.search(segment))
            )
    return False


def _candidate_stable_key(project_ref: str, candidate: Mapping[str, Any]) -> str:
    return stable_id(
        "ground.structure-extraction-candidate",
        project_ref,
        str(candidate.get("candidate_id") or ""),
    )


def _deduplicate_model_candidates(
    project_ref: str,
    candidates: Sequence[Mapping[str, Any]],
    *,
    rejected: Counter,
) -> list[dict[str, Any]]:
    """Collapse exact repeats while retaining every colliding value for the model."""

    grouped: dict[str, dict[str, dict[str, Any]]] = {}
    order: list[tuple[str, str]] = []
    for raw in candidates:
        candidate = dict(raw["candidate"])
        primary = _candidate_stable_key(project_ref, candidate)
        fingerprint = canonical_hash(candidate)
        variants = grouped.setdefault(primary, {})
        if fingerprint in variants:
            rejected["duplicate_candidate"] += 1
            continue
        variants[fingerprint] = {
            "candidate": candidate,
            "decision_reasons": list(raw.get("decision_reasons") or ()),
        }
        order.append((primary, fingerprint))

    results: list[dict[str, Any]] = []
    for primary, fingerprint in order:
        variants = grouped[primary]
        item = variants[fingerprint]
        # Use the original grouping cardinality rather than trusting candidate
        # ids to distinguish different values.
        collision = len(variants) > 1
        if collision:
            item["decision_reasons"] = list(dict.fromkeys((
                *item["decision_reasons"],
                "candidate_id_collision",
            )))
            item["stable_key"] = stable_id(
                "ground.structure-extraction-candidate-collision",
                project_ref,
                str(item["candidate"].get("candidate_id") or ""),
                fingerprint,
            )
        else:
            item["stable_key"] = primary
        results.append(item)
    return results


def _candidate_scope(project_ref: str, candidate: Mapping[str, Any]) -> RecordScope:
    source = candidate.get("source") if isinstance(candidate.get("source"), Mapping) else {}
    drawing = str(source.get("drawing_number") or source.get("drawing_id") or "").strip()
    drawing_id = str(source.get("drawing_id") or "").strip()
    sheet = drawing_id if drawing_id.startswith("sheet:") else None
    return RecordScope(
        project_ref=project_ref,
        drawing_ref=drawing or None,
        sheet_ref=sheet,
        discipline="structure",
    )


def _append_pending(
    writer: Any,
    context: Any,
    pending: Sequence[Mapping[str, Any]],
) -> list[tuple[str, bool]]:
    if not pending:
        return []
    payloads: list[dict[str, Any]] = []
    for item in pending:
        fields = writer.next_revision_fields(str(item["stable_key"]))
        payloads.append({**dict(item), **fields})
    batch = getattr(writer, "append_facts", None)
    if callable(batch):
        return list(batch(payloads, context=context))
    results: list[tuple[str, bool]] = []
    for payload in payloads:
        latest = writer.latest_fact(str(payload["stable_key"]))
        receipt = writer.append_fact(context=context, **payload)
        ref = receipt[0][0]
        reused = latest is not None and ref == str(latest.to_record()["record_id"])
        results.append((ref, reused))
    return results


def _context_scope(context: Any) -> Any:
    scope = getattr(context, "scope", None)
    if scope is not None:
        return scope
    action = getattr(context, "action", None)
    return getattr(action, "scope", None)


__all__ = ["CAPABILITY_ID", "make_structure_specialist_ground_executor"]
