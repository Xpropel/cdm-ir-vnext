"""Compile observations and candidate groups into the L5 assertion graph."""

from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from cdm_ir.observations.levels import level_elevation_assertion_inputs
from cdm_ir.evidence.compat import canonicalize_evidence_ref

from .models import (
    SCHEMA_VERSION,
    Assertion,
    Conflict,
    DerivationRun,
    Evidence,
    ResolutionCandidate,
)


COLUMN_MARK_RE = re.compile(r"^(?:KZ|XZ|GZ|AZ|Z)\d+[A-Z]?$", re.IGNORECASE)
PILE_MARK_RE = re.compile(r"^(?:ZH|PHC|PRC|PC|P)[A-Z0-9-]*\d[A-Z0-9-]*$", re.IGNORECASE)
PILE_TYPE_RE = re.compile(r"(?:KFZ|PHC|PRC|AB\d)", re.IGNORECASE)
PILE_PROFILE_RE = re.compile(r"AB\s*(?P<size>\d{3,4})", re.IGNORECASE)


def build_assertion_graph(
    observations_dir: str | Path,
    output_dir: str | Path,
    documents_dir: str | Path | None = None,
    knowledge_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Create evidence, assertions, conflicts, and resolution candidates."""

    source = Path(observations_dir).expanduser().resolve()
    destination = Path(output_dir).expanduser().resolve()
    document_root = (
        Path(documents_dir).expanduser().resolve()
        if documents_dir is not None
        else None
    )
    knowledge_root = (
        Path(knowledge_dir).expanduser().resolve()
        if knowledge_dir is not None
        else None
    )
    observations = list(_read_jsonl(source / "observations.jsonl"))
    candidate_path = source / "candidate_groups.jsonl"
    candidates = list(_read_jsonl(candidate_path)) if candidate_path.is_file() else []
    document_semantic_observations = _read_optional_jsonl(
        document_root,
        "semantic_observations.jsonl",
    )
    document_assertions = _read_optional_jsonl(
        document_root,
        "document_assertions.jsonl",
    )
    document_candidates = _read_optional_jsonl(
        document_root,
        "semantic_candidates.jsonl",
    )
    field_observations = _read_optional_jsonl(
        document_root,
        "field_observations.jsonl",
    )
    annotations = _read_optional_jsonl(document_root, "annotations.jsonl")
    observations_by_id = {
        str(item["observation_id"]): item
        for item in observations
        if item.get("observation_id")
    }

    document_input_ids = [
        str(item.get("observation_id") or item.get("assertion_id") or item.get("candidate_id"))
        for item in (
            *document_semantic_observations,
            *document_assertions,
            *document_candidates,
        )
        if item.get("observation_id") or item.get("assertion_id") or item.get("candidate_id")
    ]
    run_seed = "|".join(sorted([*observations_by_id, *document_input_ids]))
    derivation_run_id = "derivation-run:" + _digest(run_seed or str(source))
    derivation_run = DerivationRun(
        derivation_run_id=derivation_run_id,
        method="candidate_and_document_semantics_to_assertion_graph",
        input_refs=tuple(sorted([*observations_by_id, *document_input_ids])),
        output_kinds=("Evidence", "Assertion", "Conflict", "ResolutionCandidate"),
    )

    evidence_by_source: dict[str, Evidence] = {}
    assertions: list[Assertion] = []
    for observation in observations:
        _collect_observation_evidence(observation, evidence_by_source)

    for candidate in candidates:
        observation_ref = str(candidate.get("observation_ref") or "")
        observation = observations_by_id.get(observation_ref, {})
        subject_ref = str(
            candidate.get("candidate_group_id")
            or candidate.get("candidate_id")
            or ""
        )
        if not subject_ref:
            continue
        evidence_ids = _collect_candidate_evidence(
            candidate,
            observation,
            evidence_by_source,
        )
        for predicate, value, confidence, field_evidence in _assertion_specs(candidate):
            selected_evidence = (
                _register_evidence_refs(
                    field_evidence,
                    destination=evidence_by_source,
                    role=f"{predicate}_support",
                    candidate=candidate,
                    observation=observation,
                )
                if field_evidence
                else evidence_ids
            )
            assertion_id = "assertion:" + _digest(
                "|".join(
                    [
                        subject_ref,
                        predicate,
                        json.dumps(value, ensure_ascii=False, sort_keys=True),
                    ]
                )
            )
            assertions.append(
                Assertion(
                    assertion_id=assertion_id,
                    subject_ref=subject_ref,
                    predicate=predicate,
                    value=value,
                    status="proposed",
                    basis="deterministic_candidate_projection",
                    evidence_refs=selected_evidence,
                    observation_refs=(observation_ref,) if observation_ref else (),
                    derivation_run_ref=derivation_run_id,
                    confidence=confidence,
                )
            )

        observation_scope = _projectable_observation_level_scope(
            candidate,
            observation,
        )
        if observation_scope is not None:
            scope_evidence = _register_evidence_refs(
                observation_scope.get("evidence_refs") or (),
                destination=evidence_by_source,
                role="level_scope_support",
                candidate=candidate,
                observation=observation,
            )
            value = dict(observation_scope)
            assertion_id = "assertion:" + _digest(
                "|".join(
                    [
                        subject_ref,
                        "level_scope",
                        json.dumps(value, ensure_ascii=False, sort_keys=True),
                    ]
                )
            )
            assertions.append(
                Assertion(
                    assertion_id=assertion_id,
                    subject_ref=subject_ref,
                    predicate="level_scope",
                    value=value,
                    status="proposed",
                    basis="observation_level_scope_projection",
                    evidence_refs=scope_evidence or evidence_ids,
                    observation_refs=(observation_ref,) if observation_ref else (),
                    derivation_run_ref=derivation_run_id,
                    confidence=1.0,
                )
            )

    _emit_level_elevation_assertions(
        observations_dir=source,
        evidence_by_source=evidence_by_source,
        assertions=assertions,
        derivation_run_id=derivation_run_id,
    )
    _emit_project_datum_assertions(
        knowledge_dir=knowledge_root,
        evidence_by_source=evidence_by_source,
        assertions=assertions,
        derivation_run_id=derivation_run_id,
    )
    _emit_scope_binding_assertions(
        knowledge_dir=knowledge_root,
        evidence_by_source=evidence_by_source,
        assertions=assertions,
        derivation_run_id=derivation_run_id,
    )

    if document_root is not None:
        _project_document_semantics(
            candidates=candidates,
            semantic_observations=document_semantic_observations,
            document_assertions=document_assertions,
            semantic_candidates=document_candidates,
            field_observations=field_observations,
            annotations=annotations,
            evidence_by_source=evidence_by_source,
            assertions=assertions,
            derivation_run_id=derivation_run_id,
        )

    conflicts, resolutions = _resolve_assertion_sets(assertions)
    destination.mkdir(parents=True, exist_ok=True)
    _write_jsonl(destination / "evidence.jsonl", (
        item.to_record() for item in evidence_by_source.values()
    ))
    _write_jsonl(destination / "assertions.jsonl", (
        item.to_record() for item in assertions
    ))
    _write_jsonl(destination / "conflicts.jsonl", (
        item.to_record() for item in conflicts
    ))
    _write_jsonl(destination / "resolution_candidates.jsonl", (
        item.to_record() for item in resolutions
    ))
    _write_jsonl(destination / "derivation_runs.jsonl", [derivation_run.to_record()])

    assertion_counts = Counter(item.predicate for item in assertions)
    summary = {
        "schema_version": SCHEMA_VERSION,
        "observations": len(observations),
        "candidate_groups": len(candidates),
        "document_semantic_observations": len(document_semantic_observations),
        "document_assertions": len(document_assertions),
        "document_resolution_candidates": len(document_candidates),
        "evidence": len(evidence_by_source),
        "assertions": len(assertions),
        "assertions_by_predicate": dict(sorted(assertion_counts.items())),
        "conflicts": len(conflicts),
        "resolution_candidates": len(resolutions),
        "resolved_singletons": sum(
            item.status == "single_supported_value" for item in resolutions
        ),
    }
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "package_kind": "cdm-ir-assertion-graph",
        "inputs": {
            "observations_dir": str(source),
            "observations": "observations.jsonl",
            "candidate_groups": "candidate_groups.jsonl" if candidate_path.is_file() else None,
            "documents_dir": str(document_root) if document_root else None,
            "semantic_observations": (
                "semantic_observations.jsonl" if document_root else None
            ),
            "document_assertions": (
                "document_assertions.jsonl" if document_root else None
            ),
            "semantic_candidates": (
                "semantic_candidates.jsonl" if document_root else None
            ),
            "knowledge_dir": str(knowledge_root) if knowledge_root else None,
            "project_datums": (
                "project_datums.json" if knowledge_root else None
            ),
        },
        "outputs": {
            "evidence": "evidence.jsonl",
            "assertions": "assertions.jsonl",
            "conflicts": "conflicts.jsonl",
            "resolution_candidates": "resolution_candidates.jsonl",
            "derivation_runs": "derivation_runs.jsonl",
            "summary": "summary.json",
        },
        "content_summary": summary,
    }
    _write_json(destination / "summary.json", summary)
    _write_json(destination / "manifest.json", manifest)
    return manifest


def _emit_level_elevation_assertions(
    *,
    observations_dir: Path,
    evidence_by_source: dict[str, Evidence],
    assertions: list[Assertion],
    derivation_run_id: str,
) -> None:
    spatial_objects_path = observations_dir / "spatial_objects.jsonl"
    if not spatial_objects_path.is_file():
        return
    spatial_objects = list(_read_jsonl(spatial_objects_path))
    for item in level_elevation_assertion_inputs(spatial_objects):
        if item.get("value") is None or not item.get("level_ref"):
            continue
        evidence_ids = tuple(
            dict.fromkeys(
                _register_evidence(
                    evidence_by_source,
                    source_ref=str(ref),
                    role="level_elevation_support",
                    sheet_ref=None,
                    view_ref=None,
                    observation_ref=None,
                )
                for ref in item.get("evidence_refs") or []
            )
        )
        value = {"value": item["value"], "unit": item["unit"]}
        assertion_id = "assertion:" + _digest(
            "|".join(
                [
                    str(item["level_ref"]),
                    "level_elevation_m",
                    json.dumps(value, ensure_ascii=False, sort_keys=True),
                ]
            )
        )
        assertions.append(
            Assertion(
                assertion_id=assertion_id,
                subject_ref=str(item["level_ref"]),
                predicate="level_elevation_m",
                value=value,
                status="proposed",
                basis=str(item["basis"]),
                evidence_refs=evidence_ids,
                observation_refs=(),
                derivation_run_ref=derivation_run_id,
                confidence=None,
            )
        )


def _emit_project_datum_assertions(
    *,
    knowledge_dir: Path | None,
    evidence_by_source: dict[str, Evidence],
    assertions: list[Assertion],
    derivation_run_id: str,
) -> None:
    """把读图协奏器 S1 解出的工程基准落为 L5 project_datum 断言。"""

    if knowledge_dir is None:
        return
    datums_path = knowledge_dir / "project_datums.json"
    if not datums_path.is_file():
        return
    record = json.loads(datums_path.read_text(encoding="utf-8"))
    for field, item in sorted((record.get("datums") or {}).items()):
        if not isinstance(item, Mapping) or item.get("status") != "resolved":
            continue
        evidence_ids = tuple(
            dict.fromkeys(
                _register_evidence(
                    evidence_by_source,
                    source_ref=str(ref),
                    role="project_datum_support",
                    sheet_ref=None,
                    view_ref=None,
                    observation_ref=None,
                )
                for ref in item.get("evidence_refs") or []
            )
        )
        value = {
            "name": field,
            "value": item.get("value"),
            "unit": item.get("unit"),
        }
        _append_assertion(
            assertions,
            subject_ref=f"project-datum:{field}",
            predicate="project_datum",
            value=value,
            status="proposed",
            basis=str(
                item.get("origin") or "document_evidence_llm_proposal"
            ),
            evidence_refs=evidence_ids,
            observation_refs=(),
            derivation_run_id=derivation_run_id,
            confidence=None,
        )


def _emit_scope_binding_assertions(
    *,
    knowledge_dir: Path | None,
    evidence_by_source: dict[str, Evidence],
    assertions: list[Assertion],
    derivation_run_id: str,
) -> None:
    """把条款作用域绑定（bind_scope_to_objects）落为 L5 规则断言。

    效力层级（docs/discuss.md 7.6 决策3）：具体标注压倒通用说明——被压倒
    的规则断言不删除，status 标 ``overridden_by_specific``，value 内
    ``overridden_by`` 指向压倒它的具体断言 ID；具体断言不动。谓词按规则
    唯一（scope_rule:<kind>:<digest>），异质规则不互相构成伪冲突。
    """

    if knowledge_dir is None:
        return
    notes_rules_path = knowledge_dir / "notes_rules.json"
    bindings_path = knowledge_dir / "scope_bindings.json"
    if not bindings_path.is_file() or not notes_rules_path.is_file():
        return
    record = json.loads(bindings_path.read_text(encoding="utf-8"))
    for rule in record.get("rules") or []:
        if not isinstance(rule, Mapping):
            continue
        rule_id = str(rule.get("rule_id") or "")
        expression = rule.get("scope_expression") or {}
        requirement_kind = (
            expression.get("requirement_kind")
            if isinstance(expression, Mapping)
            else None
        )
        evidence_ids = tuple(
            dict.fromkeys(
                _register_evidence(
                    evidence_by_source,
                    source_ref=str(ref),
                    role="scope_binding_support",
                    sheet_ref=None,
                    view_ref=None,
                    observation_ref=None,
                )
                for ref in rule.get("evidence_refs") or []
            )
        )
        predicate = (
            f"scope_rule:{requirement_kind or 'other'}:{_digest(rule_id)[:8]}"
        )
        for binding in rule.get("bindings") or []:
            if not isinstance(binding, Mapping):
                continue
            object_id = str(binding.get("object_id") or "")
            binding_status = str(binding.get("binding_status") or "")
            if not object_id or binding_status not in (
                "rule_applies",
                "overridden_by_specific",
            ):
                continue
            value: dict[str, Any] = {
                "rule_id": rule_id,
                "requirement_kind": requirement_kind,
                "requirement": rule.get("requirement"),
                "value_text": rule.get("value_text"),
                "matched_via": binding.get("matched_via"),
                "binding_status": binding_status,
            }
            if binding_status == "overridden_by_specific":
                value["overridden_by"] = list(binding.get("overridden_by") or [])
                value["conflict"] = dict(binding.get("conflict") or {})
            _append_assertion(
                assertions,
                subject_ref=object_id,
                predicate=predicate,
                value=value,
                status=(
                    "overridden_by_specific"
                    if binding_status == "overridden_by_specific"
                    else "proposed"
                ),
                basis="scope_binding_deterministic_match",
                evidence_refs=evidence_ids,
                observation_refs=(rule_id,),
                derivation_run_id=derivation_run_id,
                confidence=None,
            )


def _collect_observation_evidence(
    observation: Mapping[str, Any],
    destination: dict[str, Evidence],
) -> None:
    context = observation.get("document_context") or {}
    for source_ref in observation.get("evidence_refs") or []:
        _register_evidence(
            destination,
            source_ref=str(source_ref),
            role="observation_source",
            sheet_ref=context.get("sheet_ref"),
            view_ref=context.get("view_ref"),
            observation_ref=observation.get("observation_id"),
        )


def _collect_candidate_evidence(
    candidate: Mapping[str, Any],
    observation: Mapping[str, Any],
    destination: dict[str, Evidence],
) -> tuple[str, ...]:
    context = observation.get("document_context") or {}
    evidence_ids: list[str] = []
    references: list[Any] = []
    references.extend(candidate.get("evidence_refs") or [])
    references.extend(candidate.get("geometry_refs") or [])
    for reference in references:
        if isinstance(reference, Mapping):
            for key in ("source_record_id", "occurrence_id", "source_ref"):
                if reference.get(key):
                    source_ref = str(reference[key])
                    evidence_ids.append(
                        _register_evidence(
                            destination,
                            source_ref=source_ref,
                            role="candidate_geometry",
                            sheet_ref=candidate.get("sheet_ref") or context.get("sheet_ref"),
                            view_ref=candidate.get("view_ref") or context.get("view_ref"),
                            observation_ref=observation.get("observation_id"),
                        )
                    )
        elif reference:
            evidence_ids.append(
                _register_evidence(
                    destination,
                    source_ref=str(reference),
                    role="candidate_source",
                    sheet_ref=candidate.get("sheet_ref") or context.get("sheet_ref"),
                    view_ref=candidate.get("view_ref") or context.get("view_ref"),
                    observation_ref=observation.get("observation_id"),
                )
            )
    return tuple(dict.fromkeys(evidence_ids))


def _register_evidence_refs(
    references: Iterable[Any],
    *,
    destination: dict[str, Evidence],
    role: str,
    candidate: Mapping[str, Any],
    observation: Mapping[str, Any],
) -> tuple[str, ...]:
    context = observation.get("document_context") or {}
    evidence_ids: list[str] = []
    revision = str(observation.get("revision_key") or candidate.get("revision_key") or "")
    if not revision:
        obs_id = str(observation.get("observation_id") or "")
        parts = obs_id.split(":")
        if len(parts) >= 2:
            revision = parts[1]
    for reference in references:
        values: list[str] = []
        if isinstance(reference, Mapping):
            values.extend(
                str(reference[key])
                for key in ("source_record_id", "occurrence_id", "source_ref")
                if reference.get(key)
            )
        elif reference:
            values.append(str(reference))
        for source_ref in values:
            canon = canonicalize_evidence_ref(source_ref, revision_key=revision or None)
            if canon:
                source_ref = canon
            if source_ref.startswith("evidence:") and source_ref in destination:
                evidence_ids.append(source_ref)
                continue
            evidence_ids.append(
                _register_evidence(
                    destination,
                    source_ref=source_ref,
                    role=role,
                    sheet_ref=candidate.get("sheet_ref") or context.get("sheet_ref"),
                    view_ref=candidate.get("view_ref") or context.get("view_ref"),
                    observation_ref=observation.get("observation_id"),
                )
            )
    return tuple(dict.fromkeys(evidence_ids))


def _register_evidence(
    destination: dict[str, Evidence],
    *,
    source_ref: str,
    role: str,
    sheet_ref: Any,
    view_ref: Any,
    observation_ref: Any,
) -> str:
    evidence_id = "evidence:" + _digest(source_ref)
    if evidence_id not in destination:
        destination[evidence_id] = Evidence(
            evidence_id=evidence_id,
            evidence_kind=_evidence_kind(source_ref),
            source_ref=source_ref,
            role=role,
            sheet_ref=str(sheet_ref) if sheet_ref else None,
            view_ref=str(view_ref) if view_ref else None,
            observation_ref=str(observation_ref) if observation_ref else None,
        )
    return evidence_id


def _assertion_specs(
    candidate: Mapping[str, Any],
) -> Iterable[tuple[str, Any, float | None, tuple[str, ...]]]:
    candidate_kind = candidate.get("candidate_kind") or candidate.get("kind")
    normalized_kind = str(candidate_kind or "").lower()
    if candidate_kind:
        yield "element_class", candidate_kind, 1.0, ()

    marks = candidate.get("member_mark_candidates") or []
    if isinstance(candidate.get("member_mark"), str):
        marks = [{"value": candidate["member_mark"]}, *marks]
    for item in marks:
        value = (
            item.get("value")
            or item.get("normalized_value")
            or item.get("member_mark")
            or item.get("text")
        ) if isinstance(item, Mapping) else item
        if not value:
            continue
        evidence_refs = tuple(
            str(ref) for ref in (item.get("evidence_refs") or [])
        ) if isinstance(item, Mapping) else ()
        confidence = item.get("confidence") if isinstance(item, Mapping) else None
        role = str(
            item.get("role") or item.get("semantic_role") or ""
        ).lower() if isinstance(item, Mapping) else ""
        predicate = "member_mark"
        if "pile" in normalized_kind:
            if role == "pile_type_designation":
                predicate = "pile_type_designation"
            elif role == "pile_mark":
                predicate = "pile_mark"
            elif role == "pile_cap_mark":
                predicate = "pile_cap_mark"
            elif _looks_like_pile_type_designation(value):
                predicate = "pile_type_designation"
            elif normalized_kind == "pile":
                predicate = "pile_mark"
        yield predicate, value, _number(confidence), evidence_refs

    profile = candidate.get("profile_candidate") or candidate.get("profile")
    if profile:
        profile_evidence = tuple(profile.get("evidence_refs") or ()) if isinstance(profile, Mapping) else ()
        yield "profile", profile, _number(candidate.get("profile_confidence")), profile_evidence

    material_candidates = candidate.get("material_candidates") or []
    material = candidate.get("material_candidate") or candidate.get("material")
    if material:
        material_candidates = [material, *material_candidates]
    for item in material_candidates:
        value = item.get("value") if isinstance(item, Mapping) and "value" in item else item
        if value:
            evidence_refs = tuple(item.get("evidence_refs") or ()) if isinstance(item, Mapping) else ()
            confidence = item.get("confidence") if isinstance(item, Mapping) else None
            yield "material", value, _number(confidence), evidence_refs

    reinforcement = candidate.get("reinforcement_candidate") or candidate.get("reinforcement")
    if reinforcement:
        evidence_refs = tuple(reinforcement.get("evidence_refs") or ()) if isinstance(reinforcement, Mapping) else ()
        confidence = reinforcement.get("confidence") if isinstance(reinforcement, Mapping) else None
        yield "reinforcement", reinforcement, _number(confidence), evidence_refs

    grid_location = candidate.get("grid_location_candidate") or candidate.get("grid_location")
    if grid_location:
        yield "grid_location", grid_location, _number(candidate.get("grid_confidence")), ()

    level_scope = candidate.get("level_scope")
    if level_scope:
        yield "level_scope", level_scope, _number(candidate.get("scope_confidence")), ()

    center = candidate.get("center") or candidate.get("center_local")
    if center:
        yield "plan_center", center, _number(candidate.get("geometry_confidence")), ()

    requirements = candidate.get("parameter_requirements")
    if requirements:
        yield "parameter_requirements", requirements, 1.0, ()


def _projectable_observation_level_scope(
    candidate: Mapping[str, Any],
    observation: Mapping[str, Any],
) -> Mapping[str, Any] | None:
    """候选无自有作用域时，把已解析页作用域投影到候选的正式断言链。"""

    if candidate.get("level_scope"):
        return None
    scope = observation.get("level_scope")
    if not isinstance(scope, Mapping) or scope.get("status") != "resolved":
        return None
    if scope.get("scope_kind") in (None, "", "unknown"):
        return None
    has_level = bool(
        scope.get("level_ref")
        or scope.get("level_refs")
        or scope.get("bottom_level_ref")
        or scope.get("top_level_ref")
        or scope.get("storey_scope_ref")
    )
    return scope if has_level else None


def _project_document_semantics(
    *,
    candidates: Sequence[Mapping[str, Any]],
    semantic_observations: Sequence[Mapping[str, Any]],
    document_assertions: Sequence[Mapping[str, Any]],
    semantic_candidates: Sequence[Mapping[str, Any]],
    field_observations: Sequence[Mapping[str, Any]],
    annotations: Sequence[Mapping[str, Any]],
    evidence_by_source: dict[str, Evidence],
    assertions: list[Assertion],
    derivation_run_id: str,
) -> None:
    """Project document facts by reference; do not copy whole L2 records."""

    semantic_by_id = {
        str(item["observation_id"]): item
        for item in semantic_observations
        if item.get("observation_id")
    }
    for observation in semantic_observations:
        observation_ref = str(observation.get("observation_id") or "")
        if not observation_ref:
            continue
        evidence_refs = _document_evidence_refs(
            observation,
            evidence_by_source,
            role="document_semantic_observation",
            observation_ref=observation_ref,
        )
        object_type = str(observation.get("object_type") or "")
        if object_type == "ColumnTypeObservation":
            for predicate, value in (
                ("profile", observation.get("profile")),
                ("reinforcement", observation.get("reinforcement")),
                ("level_scope_raw", observation.get("scope_raw")),
                ("binding_state", observation.get("binding")),
            ):
                if value not in (None, "", {}):
                    _append_assertion(
                        assertions,
                        subject_ref=observation_ref,
                        predicate=predicate,
                        value=value,
                        status="proposed",
                        basis="document_column_type_observation",
                        evidence_refs=evidence_refs,
                        observation_refs=(observation_ref,),
                        derivation_run_id=derivation_run_id,
                        confidence=1.0,
                    )
        elif object_type == "ScopeRuleObservation" and observation.get("parsed_scope"):
            _append_assertion(
                assertions,
                subject_ref=observation_ref,
                predicate="level_scope",
                value=observation["parsed_scope"],
                status="proposed",
                basis="document_scope_rule_observation",
                evidence_refs=evidence_refs,
                observation_refs=(observation_ref,),
                derivation_run_id=derivation_run_id,
                confidence=1.0,
            )

    _project_column_marks(
        candidates,
        annotations,
        evidence_by_source,
        assertions,
        derivation_run_id,
    )
    _project_column_schedule(
        candidates,
        semantic_observations,
        evidence_by_source,
        assertions,
        derivation_run_id,
    )
    _project_pile_schedule(
        candidates,
        field_observations,
        evidence_by_source,
        assertions,
        derivation_run_id,
    )
    _project_document_assertions(
        candidates,
        document_assertions,
        evidence_by_source,
        assertions,
        derivation_run_id,
    )
    _project_semantic_candidates(
        semantic_candidates,
        semantic_by_id,
        evidence_by_source,
        assertions,
        derivation_run_id,
    )
    _project_storey_facts(
        field_observations,
        _foundation_level_refs(candidates),
        evidence_by_source,
        assertions,
        derivation_run_id,
    )


def _project_column_marks(
    candidates: Sequence[Mapping[str, Any]],
    annotations: Sequence[Mapping[str, Any]],
    evidence_by_source: dict[str, Evidence],
    assertions: list[Assertion],
    derivation_run_id: str,
) -> None:
    marks_by_sheet: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for annotation in annotations:
        if COLUMN_MARK_RE.fullmatch(str(annotation.get("text") or "").strip()):
            marks_by_sheet[str(annotation.get("sheet_ref") or "")].append(annotation)
    for candidate in candidates:
        if not _is_candidate_kind(candidate, "column"):
            continue
        center = _bbox_center(candidate.get("source_bbox"))
        if center is None:
            continue
        choices: list[tuple[float, Mapping[str, Any]]] = []
        for annotation in marks_by_sheet.get(str(candidate.get("sheet_ref") or ""), []):
            mark_center = _bbox_center(annotation.get("bbox"))
            if mark_center is None:
                continue
            choices.append((math.dist(center, mark_center), annotation))
        if not choices:
            continue
        distance, mark = min(choices, key=lambda item: item[0])
        if distance > 2500.0:
            continue
        observation_ref = str(mark.get("annotation_id") or "")
        evidence_refs = _document_evidence_refs(
            mark,
            evidence_by_source,
            role="nearest_column_mark",
            observation_ref=observation_ref,
        )
        _append_assertion(
            assertions,
            subject_ref=_candidate_id(candidate),
            predicate="member_mark",
            value=str(mark.get("text") or "").strip(),
            status="proposed",
            basis="nearest_document_annotation_in_same_sheet_view",
            evidence_refs=evidence_refs,
            observation_refs=(observation_ref,) if observation_ref else (),
            derivation_run_id=derivation_run_id,
            confidence=0.95,
        )


def _project_column_schedule(
    candidates: Sequence[Mapping[str, Any]],
    semantic_observations: Sequence[Mapping[str, Any]],
    evidence_by_source: dict[str, Evidence],
    assertions: list[Assertion],
    derivation_run_id: str,
) -> None:
    schedules = [
        observation
        for observation in semantic_observations
        if observation.get("object_type") == "ColumnTypeObservation"
    ]
    scope_rules: dict[str, Mapping[str, Any]] = {}
    for observation in semantic_observations:
        if observation.get("object_type") != "ScopeRuleObservation":
            continue
        for target_ref in observation.get("applies_to_observation_refs") or []:
            scope_rules.setdefault(str(target_ref), observation)

    for candidate in candidates:
        if not _is_candidate_kind(candidate, "column"):
            continue
        candidate_ref = _candidate_id(candidate)
        candidate_marks = {
            _normalise_member_mark(item.value)
            for item in assertions
            if item.subject_ref == candidate_ref
            and item.predicate == "member_mark"
            and _normalise_member_mark(item.value)
        }
        mark_evidence = tuple(
            dict.fromkeys(
                ref
                for item in assertions
                if item.subject_ref == candidate_ref
                and item.predicate == "member_mark"
                for ref in item.evidence_refs
            )
        )
        ranked_matches: list[
            tuple[tuple[int, int, int, int], str, float, Mapping[str, Any]]
        ] = []
        for observation in schedules:
            match = _column_schedule_match(
                candidate,
                observation,
                scope_rules.get(str(observation.get("observation_id") or "")),
                candidate_marks,
            )
            if match is not None:
                ranked_matches.append((*match, observation))
        if not ranked_matches:
            continue
        best_rank = min(item[0] for item in ranked_matches)
        matches = [item for item in ranked_matches if item[0] == best_rank]
        for _, basis, confidence, observation in matches:
            observation_ref = str(observation.get("observation_id") or "")
            evidence_refs = tuple(
                dict.fromkeys(
                    (
                        *_document_evidence_refs(
                            observation,
                            evidence_by_source,
                            role=(
                                "column_schedule_binding"
                                if len(matches) == 1
                                else "column_schedule_binding_alternative"
                            ),
                            observation_ref=observation_ref,
                        ),
                        *mark_evidence,
                    )
                )
            )
            reinforcement = observation.get("reinforcement")
            if reinforcement:
                _append_assertion(
                    assertions,
                    subject_ref=candidate_ref,
                    predicate="reinforcement",
                    value=reinforcement,
                    status="proposed",
                    basis=basis,
                    evidence_refs=evidence_refs,
                    observation_refs=(observation_ref,),
                    derivation_run_id=derivation_run_id,
                    confidence=confidence,
                )
            _append_assertion(
                assertions,
                subject_ref=candidate_ref,
                predicate="column_schedule_binding",
                value=observation_ref,
                status="proposed",
                basis=basis,
                evidence_refs=evidence_refs,
                observation_refs=(observation_ref,),
                derivation_run_id=derivation_run_id,
                confidence=confidence,
            )


def _column_schedule_match(
    candidate: Mapping[str, Any],
    observation: Mapping[str, Any],
    scope_rule: Mapping[str, Any] | None,
    candidate_marks: set[str],
) -> tuple[tuple[int, int, int, int], str, float] | None:
    schedule_mark = _normalise_member_mark(observation.get("member_mark"))
    if candidate_marks and schedule_mark:
        if schedule_mark not in candidate_marks:
            return None
        mark_rank = 0
    else:
        mark_rank = 1

    scope_relation = _scope_relationship(
        candidate.get("level_scope"),
        {
            "scope_raw": observation.get("scope_raw"),
            "parsed_scope": (scope_rule or {}).get("parsed_scope"),
            "rule_scope_raw": (scope_rule or {}).get("scope_raw"),
        },
    )
    if scope_relation == "disjoint":
        return None
    scope_rank = 0 if scope_relation == "overlap" else 1

    candidate_profile = _profile_dimensions_mm(
        candidate.get("profile_candidate") or candidate.get("profile")
    )
    schedule_profile = _profile_dimensions_mm(observation.get("profile"))
    if candidate_profile is not None and schedule_profile is not None:
        profile_relation = (
            "match" if candidate_profile == schedule_profile else "mismatch"
        )
    else:
        profile_relation = "unknown"
    if profile_relation == "mismatch" and mark_rank != 0:
        return None
    profile_rank = {"match": 0, "unknown": 1, "mismatch": 2}[profile_relation]

    candidate_sheet = str(candidate.get("sheet_ref") or "")
    schedule_sheet = str((observation.get("document_context") or {}).get("sheet_ref") or "")
    same_sheet = bool(candidate_sheet and candidate_sheet == schedule_sheet)
    if mark_rank == 0:
        basis = "member_mark_exact"
        confidence = 1.0
    elif scope_relation == "overlap" and profile_relation == "match":
        basis = "scope_overlap_and_profile_match"
        confidence = 0.9
    elif same_sheet and profile_relation == "match":
        basis = "same_sheet_profile_fallback"
        confidence = 0.75
    else:
        return None
    if not same_sheet:
        basis = "cross_sheet_" + basis
    return (mark_rank, scope_rank, profile_rank, 0 if same_sheet else 1), basis, confidence


def _project_pile_schedule(
    candidates: Sequence[Mapping[str, Any]],
    field_observations: Sequence[Mapping[str, Any]],
    evidence_by_source: dict[str, Evidence],
    assertions: list[Assertion],
    derivation_run_id: str,
) -> None:
    rows: dict[tuple[str, int], list[Mapping[str, Any]]] = defaultdict(list)
    for observation in field_observations:
        field = observation.get("field") or {}
        table_ref = str(observation.get("table_ref") or "")
        row_index = field.get("row_index")
        if table_ref and isinstance(row_index, int):
            rows[(table_ref, row_index)].append(observation)

    schedule_rows: list[dict[str, Any]] = []
    for items in rows.values():
        mark_item = next(
            (
                item
                for item in items
                if PILE_MARK_RE.fullmatch(_field_text(item))
            ),
            None,
        )
        designation_item = next(
            (
                item
                for item in items
                if _looks_like_pile_type_designation(_field_text(item))
            ),
            None,
        )
        if mark_item is None or designation_item is None:
            continue
        designation = _field_text(designation_item)
        dimension_match = PILE_PROFILE_RE.search(designation)
        context = mark_item.get("document_context") or {}
        schedule_rows.append(
            {
                "sheet_ref": str(context.get("sheet_ref") or ""),
                "mark_item": mark_item,
                "designation_item": designation_item,
                "profile_size_mm": (
                    float(dimension_match.group("size"))
                    if dimension_match
                    else None
                ),
            }
        )

    for candidate in candidates:
        if str(candidate.get("candidate_kind") or "").lower() != "pile":
            continue
        dimensions = _profile_dimensions_mm(candidate.get("profile_candidate"))
        # 桩若已有标签指派的桩型标记，桩表行必须同标记才可绑定；
        # 没有标记时保留同页同截面多行并存（如实冲突，交人工/LLM）。
        assigned_mark = next(
            (
                _normalise_member_mark(item.get("value"))
                for item in candidate.get("member_mark_candidates") or []
                if isinstance(item, Mapping)
                and str(item.get("role") or "").lower() == "pile_mark"
                and item.get("value")
            ),
            "",
        )
        matching_rows = []
        for row in schedule_rows:
            if row["sheet_ref"] != str(candidate.get("sheet_ref") or ""):
                continue
            if assigned_mark and _normalise_member_mark(
                _field_text(row["mark_item"])
            ) != assigned_mark:
                continue
            size = row["profile_size_mm"]
            if size is not None and dimensions is not None and not all(
                abs(value - size) <= 1.0 for value in dimensions
            ):
                continue
            matching_rows.append(row)
        # 平面没有桩型标记时，同截面多行不得全绑，否则 ZH1/ZH2 会变成假冲突。
        if not assigned_mark and len(matching_rows) > 1:
            continue
        for row in matching_rows:
            mark_item = row["mark_item"]
            designation_item = row["designation_item"]
            mark_ref = str(mark_item.get("observation_id") or "")
            designation_ref = str(designation_item.get("observation_id") or "")
            mark_evidence = _document_evidence_refs(
                mark_item,
                evidence_by_source,
                role="pile_schedule_mark",
                observation_ref=mark_ref,
            )
            designation_evidence = _document_evidence_refs(
                designation_item,
                evidence_by_source,
                role="pile_schedule_type_designation",
                observation_ref=designation_ref,
            )
            subject_ref = _candidate_id(candidate)
            _append_assertion(
                assertions,
                subject_ref=subject_ref,
                predicate="pile_mark",
                value=_field_text(mark_item),
                status="proposed",
                basis="same_sheet_pile_schedule_row_and_matching_plan_profile",
                evidence_refs=mark_evidence,
                observation_refs=(mark_ref,),
                derivation_run_id=derivation_run_id,
                confidence=0.95,
            )
            _append_assertion(
                assertions,
                subject_ref=subject_ref,
                predicate="pile_type_designation",
                value=_field_text(designation_item),
                status="proposed",
                basis="same_sheet_pile_schedule_row_and_matching_plan_profile",
                evidence_refs=designation_evidence,
                observation_refs=(designation_ref,),
                derivation_run_id=derivation_run_id,
                confidence=0.95,
            )


def _project_document_assertions(
    candidates: Sequence[Mapping[str, Any]],
    document_assertions: Sequence[Mapping[str, Any]],
    evidence_by_source: dict[str, Evidence],
    assertions: list[Assertion],
    derivation_run_id: str,
) -> None:
    for document_assertion in document_assertions:
        source_assertion_ref = str(document_assertion.get("assertion_id") or "")
        evidence_refs = _document_evidence_refs(
            document_assertion,
            evidence_by_source,
            role="document_assertion",
            observation_ref=source_assertion_ref,
        )
        observation_refs = tuple(
            str(ref) for ref in document_assertion.get("observation_refs") or [] if ref
        )
        predicate = str(document_assertion.get("predicate") or "")
        value = document_assertion.get("value")
        subject_ref = str(document_assertion.get("subject_ref") or "")
        if subject_ref and predicate and value is not None:
            _append_assertion(
                assertions,
                subject_ref=subject_ref,
                predicate=predicate,
                value=value,
                status=str(document_assertion.get("status") or "proposed"),
                basis=str(document_assertion.get("basis") or "document_assertion"),
                evidence_refs=evidence_refs,
                observation_refs=observation_refs,
                derivation_run_id=derivation_run_id,
                confidence=1.0,
            )
        applicability = document_assertion.get("applicability") or {}
        if predicate != "material.concrete_strength_grade":
            continue
        category_text = str(applicability.get("component_category_raw") or "")
        if "柱" not in category_text:
            continue
        for candidate in candidates:
            if not _is_candidate_kind(candidate, "column"):
                continue
            if str(candidate.get("sheet_ref") or "") != subject_ref:
                continue
            projected_value = {
                **(dict(value) if isinstance(value, Mapping) else {"value": value}),
                "applicability": dict(applicability),
                "scope_status": "applies_to_declared_storey_only",
            }
            _append_assertion(
                assertions,
                subject_ref=_candidate_id(candidate),
                predicate="material",
                value=projected_value,
                status="proposed",
                basis="document_material_assertion_matching_component_category_and_sheet",
                evidence_refs=evidence_refs,
                observation_refs=observation_refs,
                derivation_run_id=derivation_run_id,
                confidence=0.95,
            )


def _project_semantic_candidates(
    semantic_candidates: Sequence[Mapping[str, Any]],
    semantic_by_id: Mapping[str, Mapping[str, Any]],
    evidence_by_source: dict[str, Evidence],
    assertions: list[Assertion],
    derivation_run_id: str,
) -> None:
    for candidate in semantic_candidates:
        subject_ref = str(candidate.get("alternative_group_ref") or "")
        observation_ref = str(candidate.get("column_type_observation_ref") or "")
        if not subject_ref or not observation_ref:
            continue
        source_record = candidate
        if not candidate.get("source_refs") and observation_ref in semantic_by_id:
            source_record = semantic_by_id[observation_ref]
        evidence_refs = _document_evidence_refs(
            source_record,
            evidence_by_source,
            role="unresolved_column_type_binding",
            observation_ref=observation_ref,
        )
        _append_assertion(
            assertions,
            subject_ref=subject_ref,
            predicate="column_type_binding",
            value=observation_ref,
            status="proposed",
            basis=str(candidate.get("reason_code") or "document_semantic_candidate"),
            evidence_refs=evidence_refs,
            observation_refs=(observation_ref,),
            derivation_run_id=derivation_run_id,
            confidence=0.5,
        )


def _project_storey_facts(
    field_observations: Sequence[Mapping[str, Any]],
    foundation_level_refs: Sequence[str],
    evidence_by_source: dict[str, Evidence],
    assertions: list[Assertion],
    derivation_run_id: str,
) -> None:
    by_table: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for item in field_observations:
        if item.get("table_ref"):
            by_table[str(item["table_ref"])].append(item)
    for table_ref, items in by_table.items():
        headers: dict[str, int] = {}
        for item in items:
            text = _field_text(item).replace(" ", "")
            column = (item.get("field") or {}).get("column_index")
            if not isinstance(column, int):
                continue
            if text == "楼层":
                headers["storey"] = column
            elif text.startswith("标高"):
                headers["elevation"] = column
            elif text.startswith("层高"):
                headers["height"] = column
        if set(headers) != {"storey", "elevation", "height"}:
            continue
        rows: dict[int, dict[int, Mapping[str, Any]]] = defaultdict(dict)
        for item in items:
            field = item.get("field") or {}
            row = field.get("row_index")
            column = field.get("column_index")
            if isinstance(row, int) and isinstance(column, int):
                rows[row][column] = item
        for row_index, cells in rows.items():
            storey_item = cells.get(headers["storey"])
            elevation_item = cells.get(headers["elevation"])
            height_item = cells.get(headers["height"])
            if not storey_item or not elevation_item or not height_item:
                continue
            storey_label = _field_text(storey_item)
            elevation = _number(_field_text(elevation_item))
            height = _number(_field_text(height_item))
            if not storey_label.isdigit() or elevation is None or height is None:
                continue
            context = storey_item.get("document_context") or {}
            subject_ref = "storey-observation:" + _digest(
                f"{table_ref}|{row_index}|{storey_label}"
            )
            specs = (
                ("storey_label", storey_label, storey_item),
                ("base_elevation_m", elevation, elevation_item),
                ("storey_height_m", height, height_item),
            )
            for predicate, value, source_item in specs:
                observation_ref = str(source_item.get("observation_id") or "")
                evidence_refs = _document_evidence_refs(
                    source_item,
                    evidence_by_source,
                    role=f"storey_{predicate}",
                    observation_ref=observation_ref,
                )
                _append_assertion(
                    assertions,
                    subject_ref=subject_ref,
                    predicate=predicate,
                    value=value,
                    status="proposed",
                    basis="document_storey_schedule_fields",
                    evidence_refs=evidence_refs,
                    observation_refs=(observation_ref,),
                    derivation_run_id=derivation_run_id,
                    confidence=1.0,
                )
            relation_value = {
                "candidate_storey_ref": subject_ref,
                "candidate_base_elevation_m": elevation,
                "candidate_sheet_ref": context.get("sheet_ref"),
                "relation_status": "unresolved_no_direct_equivalence_evidence",
            }
            relation_evidence = _document_evidence_refs(
                elevation_item,
                evidence_by_source,
                role="possible_foundation_top_correspondence",
                observation_ref=str(elevation_item.get("observation_id") or ""),
            )
            if len(foundation_level_refs) == 1:
                _append_assertion(
                    assertions,
                    subject_ref=foundation_level_refs[0],
                    predicate="possible_storey_base_correspondence",
                    value=relation_value,
                    status="candidate_unresolved",
                    basis="foundation_top_and_storey_base_not_directly_equated",
                    evidence_refs=relation_evidence,
                    observation_refs=(str(elevation_item.get("observation_id") or ""),),
                    derivation_run_id=derivation_run_id,
                    confidence=None,
                )


def _append_assertion(
    assertions: list[Assertion],
    *,
    subject_ref: str,
    predicate: str,
    value: Any,
    status: str,
    basis: str,
    evidence_refs: Sequence[str],
    observation_refs: Sequence[str],
    derivation_run_id: str,
    confidence: float | None,
) -> None:
    if not subject_ref or not predicate:
        return
    assertion_id = "assertion:" + _digest(
        "|".join([subject_ref, predicate, _canonical(value), basis])
    )
    assertions.append(
        Assertion(
            assertion_id=assertion_id,
            subject_ref=subject_ref,
            predicate=predicate,
            value=value,
            status=status,
            basis=basis,
            evidence_refs=tuple(dict.fromkeys(str(ref) for ref in evidence_refs if ref)),
            observation_refs=tuple(
                dict.fromkeys(str(ref) for ref in observation_refs if ref)
            ),
            derivation_run_ref=derivation_run_id,
            confidence=confidence,
        )
    )


def _document_evidence_refs(
    record: Mapping[str, Any],
    destination: dict[str, Evidence],
    *,
    role: str,
    observation_ref: str,
) -> tuple[str, ...]:
    context = record.get("document_context") or {}
    sheet_ref = record.get("sheet_ref") or context.get("sheet_ref")
    view_ref = record.get("view_ref") or context.get("view_ref")
    result: list[str] = []
    for source in record.get("source_refs") or []:
        source_ref = None
        if isinstance(source, Mapping):
            source_ref = source.get("source_record_id") or source.get("source_ref")
        elif source:
            source_ref = source
        if source_ref:
            result.append(
                _register_evidence(
                    destination,
                    source_ref=str(source_ref),
                    role=role,
                    sheet_ref=sheet_ref,
                    view_ref=view_ref,
                    observation_ref=observation_ref,
                )
            )
    return tuple(dict.fromkeys(result))


def _profile_dimensions_mm(value: Any) -> tuple[float, float] | None:
    if not isinstance(value, Mapping):
        return None
    width = _number(value.get("width_mm"))
    depth = _number(value.get("depth_mm"))
    if width is None:
        width = _number(value.get("width"))
    if depth is None:
        depth = _number(value.get("depth") or value.get("height"))
    if width is None or depth is None:
        return None
    unit = str(value.get("unit") or "").lower()
    if unit in {"m", "meter", "metre"}:
        width *= 1000.0
        depth *= 1000.0
    return tuple(sorted((round(width, 3), round(depth, 3))))


def _normalise_member_mark(value: Any) -> str:
    return re.sub(
        r"\s+",
        "",
        unicodedata.normalize("NFKC", str(value or "")),
    ).upper()


def _scope_relationship(first: Any, second: Any) -> str:
    first_text = _scope_text(first)
    second_text = _scope_text(second)
    if not first_text or not second_text:
        return "unknown"
    if first_text == second_text:
        return "overlap"

    first_parts = _scope_parts(first_text)
    second_parts = _scope_parts(second_text)
    if set(first_parts) & set(second_parts):
        return "overlap"

    first_range = _numeric_scope_range(first_parts)
    second_range = _numeric_scope_range(second_parts)
    if first_range is not None and second_range is not None:
        if first_range[1] < second_range[0] or second_range[1] < first_range[0]:
            return "disjoint"
        return "overlap"
    if len(first_parts) == 1 and len(second_parts) == 1:
        return "disjoint"
    return "unknown"


def _scope_text(value: Any) -> str:
    if not isinstance(value, Mapping):
        return _normalise_scope_text(value)
    for key in ("source_expression", "scope_raw", "rule_scope_raw"):
        if value.get(key) not in (None, ""):
            return _normalise_scope_text(value[key])
    parsed = value.get("parsed_scope")
    if isinstance(parsed, Mapping):
        nested = _scope_text(parsed)
        if nested:
            return nested
    bottom = next(
        (
            value.get(key)
            for key in (
                "start_raw",
                "bottom_label",
                "start_value",
                "bottom_elevation_m",
            )
            if value.get(key) not in (None, "")
        ),
        None,
    )
    top = next(
        (
            value.get(key)
            for key in (
                "end_raw",
                "top_label",
                "end_value",
                "top_elevation_m",
            )
            if value.get(key) not in (None, "")
        ),
        None,
    )
    if bottom not in (None, "") and top not in (None, ""):
        return _normalise_scope_text(f"{bottom}~{top}")
    single = bottom if bottom not in (None, "") else top
    return _normalise_scope_text(single)


def _normalise_scope_text(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).strip()
    text = re.sub(r"\s+", "", text)
    text = text.replace("至", "~").replace("到", "~")
    text = text.replace("～", "~").replace("—", "~").replace("–", "~")
    text = re.sub(
        r"(?<=[0-9A-Za-z\u4e00-\u9fff])-(?=[+0-9A-Za-z\u4e00-\u9fff])",
        "~",
        text,
    )
    return text.upper()


def _scope_parts(value: str) -> tuple[str, ...]:
    result: list[str] = []
    for raw in value.split("~"):
        part = raw.strip("()[]（）【】,，;；:：")
        if part.startswith("第") and part.endswith("层"):
            part = part[1:]
        if part in {"屋面层", "屋面结构层", "RF", "R"}:
            part = "屋面"
        if part:
            result.append(part)
    return tuple(result)


def _numeric_scope_range(parts: Sequence[str]) -> tuple[float, float] | None:
    values: list[float] = []
    for part in parts:
        candidate = part.replace("标高", "").rstrip("M米层")
        if candidate.startswith("±"):
            candidate = candidate[1:]
        if not re.fullmatch(r"[+\-]?\d+(?:\.\d+)?", candidate):
            return None
        values.append(float(candidate))
    if not values:
        return None
    return min(values), max(values)


def _bbox_center(value: Any) -> tuple[float, float] | None:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)) or len(value) < 4:
        return None
    numbers = [_number(item) for item in value[:4]]
    if any(item is None for item in numbers):
        return None
    return ((numbers[0] + numbers[2]) / 2.0, (numbers[1] + numbers[3]) / 2.0)


def _field_text(item: Mapping[str, Any]) -> str:
    field = item.get("field") or {}
    return str(field.get("normalized_text") or field.get("raw_text") or "").strip()


def _candidate_id(candidate: Mapping[str, Any]) -> str:
    return str(candidate.get("candidate_group_id") or candidate.get("candidate_id") or "")


def _foundation_level_refs(candidates: Sequence[Mapping[str, Any]]) -> tuple[str, ...]:
    return tuple(
        sorted(
            {
                str((candidate.get("level_scope") or {}).get("bottom_level_ref"))
                for candidate in candidates
                if (candidate.get("level_scope") or {}).get("bottom_level_ref")
                and _is_candidate_kind(candidate, "column")
            }
        )
    )


def _is_candidate_kind(candidate: Mapping[str, Any], expected: str) -> bool:
    kind = str(candidate.get("candidate_kind") or candidate.get("kind") or "").lower()
    return kind == expected or (expected == "column" and "column" in kind)


def _looks_like_pile_type_designation(value: Any) -> bool:
    text = str(value or "").strip()
    return bool(PILE_TYPE_RE.search(text) and any(character.isdigit() for character in text))


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _resolve_assertion_sets(
    assertions: Iterable[Assertion],
) -> tuple[list[Conflict], list[ResolutionCandidate]]:
    groups: dict[tuple[str, str], list[Assertion]] = defaultdict(list)
    for assertion in assertions:
        groups[(assertion.subject_ref, assertion.predicate)].append(assertion)

    conflicts: list[Conflict] = []
    resolutions: list[ResolutionCandidate] = []
    for (subject_ref, predicate), items in groups.items():
        values = {
            json.dumps(item.value, ensure_ascii=False, sort_keys=True)
            for item in items
        }
        resolution_id = "resolution-candidate:" + _digest(subject_ref + "|" + predicate)
        if len(values) == 1:
            if all(item.status == "candidate_unresolved" for item in items):
                status = "unresolved_relation_candidate"
                selected_ref = None
            else:
                selected = max(
                    items,
                    key=lambda item: item.confidence if item.confidence is not None else 0.0,
                )
                status = "single_supported_value"
                selected_ref = selected.assertion_id
        else:
            conflict_id = "conflict:" + _digest(subject_ref + "|" + predicate)
            conflicts.append(
                Conflict(
                    conflict_id=conflict_id,
                    subject_ref=subject_ref,
                    predicate=predicate,
                    assertion_refs=tuple(item.assertion_id for item in items),
                    evidence_refs=tuple(
                        sorted({ref for item in items for ref in item.evidence_refs})
                    ),
                    observation_refs=tuple(
                        sorted({ref for item in items for ref in item.observation_refs})
                    ),
                    reason_code="competing_supported_values",
                )
            )
            status = "conflicting_values"
            selected_ref = None
        resolutions.append(
            ResolutionCandidate(
                resolution_candidate_id=resolution_id,
                subject_ref=subject_ref,
                predicate=predicate,
                candidate_assertion_refs=tuple(item.assertion_id for item in items),
                selected_assertion_ref=selected_ref,
                status=status,
            )
        )
    return conflicts, resolutions


def _evidence_kind(source_ref: str) -> str:
    if source_ref.startswith("source-record:"):
        return "source_record"
    if source_ref.startswith("occurrence:"):
        return "occurrence"
    if source_ref.startswith("sheet:") or source_ref.startswith("view:"):
        return "document_object"
    return "referenced_record"


def _number(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]


from cdm_ir.core.io import iter_jsonl_strict as _read_jsonl  # noqa: E402（IO 收敛到 core）


def _read_optional_jsonl(root: Path | None, name: str) -> list[dict[str, Any]]:
    if root is None:
        return []
    path = root / name
    return list(_read_jsonl(path)) if path.is_file() else []


from cdm_ir.core.io import (  # noqa: E402（IO 收敛到 core）
    write_json as _write_json,
    write_jsonl_compact as _write_jsonl,
)
