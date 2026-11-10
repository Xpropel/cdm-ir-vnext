"""Normative CDM-IR vocabulary shared by the L0-L8 packages.

This module contains contracts only.  It deliberately does not import or call
any layer builder, resolver, geometry compiler, or query implementation.
"""

from __future__ import annotations

from typing import Any


SCHEMA_VERSION = "0.3.0"


def _object(
    object_type: str,
    layer_ids: str | tuple[str, ...],
    identity_field: str | None,
    *,
    required_references: tuple[str, ...] = (),
    optional_references: tuple[str, ...] = (),
    state_domain: str | None = None,
    provenance_requirement: str,
    coordinate_requirement: str = "none",
    maturity: str = "core",
    required_fact_fields: tuple[str, ...] = (),
    note: str | None = None,
) -> dict[str, Any]:
    """Return one declarative object entry without implementing the object."""

    layers = (layer_ids,) if isinstance(layer_ids, str) else layer_ids
    entry: dict[str, Any] = {
        "object_type": object_type,
        "layer_ids": list(layers),
        "identity_field": identity_field,
        "maturity": maturity,
        "required_references": list(required_references),
        "optional_references": list(optional_references),
        "provenance_requirement": provenance_requirement,
        "coordinate_requirement": coordinate_requirement,
    }
    if state_domain:
        entry["state_domain"] = state_domain
    if required_fact_fields:
        entry["required_fact_fields"] = list(required_fact_fields)
    if note:
        entry["note"] = note
    return entry


OBJECT_CONTRACTS: tuple[dict[str, Any], ...] = (
    # L0: immutable input and parser products.
    _object(
        "DrawingArtifact",
        "L0",
        "artifact_id",
        required_references=("artifact_revision_refs",),
        provenance_requirement="immutable_artifact",
    ),
    _object(
        "ArtifactRevision",
        "L0",
        "artifact_revision_id",
        required_references=("artifact_ref", "parser_export_refs"),
        state_domain="immutability_status",
        provenance_requirement="immutable_artifact",
    ),
    _object(
        "RawExport",
        "L0",
        "raw_export_id",
        required_references=("artifact_revision_ref",),
        provenance_requirement="immutable_artifact",
    ),
    _object(
        "ArtifactRelation",
        "L0",
        "relation_id",
        required_references=("source_ref", "target_ref"),
        provenance_requirement="immutable_artifact",
    ),
    # L1: engine-neutral facts plus reference-only two-engine fusion.
    _object(
        "SourceRecord",
        "L1",
        "source_record_id",
        required_references=("artifact_revision_ref", "coordinate_frame_ref", "raw_ref"),
        optional_references=("owner_ref", "layer_ref", "block_ref"),
        provenance_requirement="raw_reference",
        coordinate_requirement="source_frame",
        note="artifact_revision_id and coordinate_frame_id are 0.3 compatibility aliases",
    ),
    _object(
        "TypedPayload",
        "L1",
        None,
        provenance_requirement="embedded_in_source_record",
        coordinate_requirement="inherits_source_record_frame",
        maturity="abstract",
    ),
    _object(
        "SourceRelation",
        "L1",
        "source_relation_id",
        required_references=("artifact_revision_ref", "source_record_ref", "raw_ref"),
        optional_references=("target_record_ref",),
        provenance_requirement="raw_reference",
    ),
    _object(
        "CoordinateFrame",
        ("L1", "L3"),
        "coordinate_frame_id",
        optional_references=("artifact_revision_ref", "building_ref", "evidence_refs"),
        state_domain="coordinate_unit_status",
        provenance_requirement="conditional_by_frame_kind",
        coordinate_requirement="frame_definition",
        note=(
            "dwg_native_wcs requires artifact_revision_ref; building_local requires "
            "building_ref and may remain unit-unresolved"
        ),
    ),
    _object(
        "SourceRegistryObject",
        "L1",
        "source_registry_object_id",
        required_references=("artifact_revision_ref", "source_record_refs"),
        state_domain="source_presence_status",
        provenance_requirement="source_anchor",
        note="artifact_revision_id is a 0.3 compatibility alias",
    ),
    _object(
        "SourceRegistryMembership",
        "L1",
        "source_membership_id",
        required_references=("source_registry_object_ref", "source_record_ref"),
        provenance_requirement="source_anchor",
        note="current *_id foreign-key spellings are compatibility aliases",
    ),
    _object(
        "SourceFusionRelation",
        "L1",
        "fusion_relation_id",
        required_references=(
            "source_registry_object_ref",
            "source_record_ref",
            "target_record_ref",
        ),
        provenance_requirement="source_anchor",
    ),
    _object(
        "SourceGraphRelation",
        "L1",
        "source_graph_relation_id",
        required_references=("source_registry_object_ref", "target_registry_object_ref"),
        optional_references=("source_relation_refs",),
        state_domain="source_corroboration_status",
        provenance_requirement="source_anchor",
    ),
    _object(
        "SourceReadiness",
        "L1",
        "source_readiness_id",
        required_references=("registry_ref", "engine_refs"),
        optional_references=("identity_relation_refs", "difference_relation_refs"),
        state_domain="source_readiness_state",
        provenance_requirement="source_anchor",
    ),
    _object(
        "SourceReadinessReferenceChunk",
        "L1",
        "source_readiness_chunk_id",
        required_references=("source_readiness_refs",),
        provenance_requirement="reference_chunk",
    ),
    _object(
        "SourceObjectIdentity",
        "L1",
        "source_object_id",
        required_references=("artifact_revision_ref", "canonical_source_record_ref"),
        optional_references=("engine_records",),
        provenance_requirement="source_anchor",
        maturity="compatibility",
        note="superseded for new consumers by SourceRegistryObject plus memberships",
    ),
    # L2: document graph. source_refs are lightweight SourceAnchor objects.
    _object(
        "DrawingSet",
        "L2",
        "drawing_set_id",
        required_references=(
            "artifact_revision_ref",
            "coordinate_frame_ref",
            "directory_ref",
            "sheet_refs",
        ),
        provenance_requirement="source_anchor",
        coordinate_requirement="document_frame",
    ),
    _object(
        "DrawingDirectory",
        "L2",
        "drawing_directory_id",
        required_references=("drawing_set_ref", "declared_sheet_refs", "source_refs"),
        provenance_requirement="source_anchor",
        coordinate_requirement="inherits_drawing_set_frame",
    ),
    _object(
        "DeclaredSheet",
        "L2",
        "declared_sheet_id",
        required_references=("drawing_directory_ref", "source_refs"),
        provenance_requirement="source_anchor",
    ),
    _object(
        "TitleBlockTemplate",
        "L2",
        "title_block_template_id",
        required_references=("definition_owner_refs", "source_refs"),
        provenance_requirement="source_anchor",
    ),
    _object(
        "TitleBlock",
        "L2",
        "title_block_id",
        required_references=("template_ref", "insert_ref", "attribute_refs"),
        optional_references=("xrecord_refs",),
        provenance_requirement="source_anchor",
        coordinate_requirement="document_frame",
    ),
    _object(
        "Sheet",
        "L2",
        "sheet_id",
        required_references=(
            "drawing_set_ref",
            "coordinate_frame_ref",
            "title_block_ref",
            "view_refs",
            "source_refs",
        ),
        optional_references=("declared_sheet_ref",),
        provenance_requirement="source_anchor",
        coordinate_requirement="document_frame",
    ),
    _object(
        "SheetContext",
        "L2",
        "sheet_context_id",
        required_references=("sheet_ref", "view_ref", "coordinate_frame_ref", "source_refs"),
        provenance_requirement="source_anchor",
        coordinate_requirement="document_frame",
        note="sheet_id and view_id are 0.3 compatibility aliases",
    ),
    _object(
        "View",
        "L2",
        "view_id",
        required_references=("sheet_ref", "coordinate_frame_ref", "source_refs"),
        provenance_requirement="source_anchor",
        coordinate_requirement="document_frame",
    ),
    _object(
        "Region",
        "L2",
        "region_id",
        required_references=("sheet_ref", "source_refs"),
        optional_references=("view_ref", "parent_region_ref", "source_occurrence_refs"),
        provenance_requirement="source_anchor",
        coordinate_requirement="inherits_sheet_or_view_frame",
    ),
    _object(
        "Table",
        "L2",
        "table_id",
        required_references=(
            "sheet_ref",
            "view_ref",
            "region_ref",
            "cell_refs",
            "source_refs",
        ),
        state_domain="document_structure_status",
        provenance_requirement="source_anchor",
        coordinate_requirement="inherits_view_frame",
    ),
    _object(
        "TableCell",
        "L2",
        "table_cell_id",
        required_references=("table_ref", "source_refs"),
        provenance_requirement="source_anchor",
        coordinate_requirement="inherits_table_frame",
    ),
    _object(
        "Annotation",
        "L2",
        "annotation_id",
        required_references=("sheet_ref", "view_ref", "region_ref", "source_refs"),
        optional_references=("source_occurrence_ref",),
        provenance_requirement="source_anchor",
        coordinate_requirement="inherits_view_frame",
    ),
    _object(
        "DrawingReference",
        "L2",
        "drawing_reference_id",
        required_references=("sheet_ref", "view_ref", "region_ref", "source_refs"),
        optional_references=("target_sheet_ref",),
        provenance_requirement="source_anchor",
    ),
    _object(
        "DocumentRelation",
        "L2",
        "relation_id",
        required_references=("source_ref", "target_ref", "source_refs"),
        provenance_requirement="source_anchor",
        note="legacy evidence_refs containing SourceAnchor objects migrate to source_refs",
    ),
    # L3: shared building, level, grid, and transformation backbone.
    _object(
        "Project",
        "L3",
        "project_id",
        required_references=("artifact_revision_ref",),
        optional_references=("source_refs",),
        state_domain="semantic_state",
        provenance_requirement="source_anchor",
    ),
    _object(
        "Building",
        "L3",
        "building_id",
        required_references=("project_ref",),
        optional_references=("source_refs",),
        state_domain="semantic_state",
        provenance_requirement="source_anchor",
    ),
    _object(
        "Level",
        "L3",
        "level_id",
        required_references=("building_ref",),
        optional_references=("source_refs",),
        state_domain="semantic_state",
        provenance_requirement="source_anchor",
        coordinate_requirement="explicit_quantity_unit_and_datum",
    ),
    _object(
        "LevelAlias",
        "L3",
        "level_alias_id",
        required_references=("building_ref", "level_ref", "source_refs"),
        state_domain="semantic_state",
        provenance_requirement="source_anchor",
        maturity="extension",
        note="current Level.aliases embedding is the 0.3 compatibility representation",
    ),
    _object(
        "Storey",
        "L3",
        "storey_id",
        required_references=("building_ref", "bottom_level_ref", "top_level_ref"),
        optional_references=("source_refs",),
        state_domain="semantic_state",
        provenance_requirement="source_anchor",
    ),
    _object(
        "GridSystem",
        "L3",
        "grid_system_id",
        required_references=(
            "building_ref",
            "coordinate_frame_ref",
            "axis_refs",
            "intersection_refs",
            "source_refs",
        ),
        state_domain="semantic_state",
        provenance_requirement="source_anchor",
        coordinate_requirement="building_frame_with_explicit_unit_status",
    ),
    _object(
        "GridAxis",
        "L3",
        "grid_axis_id",
        required_references=("grid_system_ref", "source_refs"),
        state_domain="semantic_state",
        provenance_requirement="source_anchor",
        coordinate_requirement="inherits_grid_system_frame",
    ),
    _object(
        "GridIntersection",
        "L3",
        "grid_intersection_id",
        required_references=(
            "grid_system_ref",
            "axis_refs",
            "coordinate_frame_ref",
        ),
        optional_references=("source_refs",),
        state_domain="semantic_state",
        provenance_requirement="source_anchor",
        coordinate_requirement="building_frame_with_explicit_unit_status",
    ),
    _object(
        "ViewPlacement",
        "L3",
        "placement_id",
        required_references=(
            "view_ref",
            "building_ref",
            "source_frame_ref",
            "target_frame_ref",
            "source_refs",
        ),
        state_domain="coordinate_mapping_status",
        provenance_requirement="source_anchor",
        coordinate_requirement="source_to_target_transform",
    ),
    _object(
        "SpatialRelation",
        "L3",
        "relation_id",
        required_references=("source_ref", "target_ref"),
        optional_references=("source_refs",),
        provenance_requirement="source_anchor",
    ),
    # L4: document-anchored expressions and candidates, never final objects.
    _object(
        "Observation",
        "L4",
        "observation_id",
        required_references=("document_context", "source_refs", "derivation_run_ref"),
        state_domain="observation_state",
        provenance_requirement="observation_and_derivation",
        coordinate_requirement="document_context_frame",
        maturity="abstract",
    ),
    *(
        _object(
            name,
            "L4",
            "observation_id",
            required_references=("document_context", "source_refs", "derivation_run_ref"),
            state_domain="observation_state",
            provenance_requirement="observation_and_derivation",
            coordinate_requirement="document_context_frame",
        )
        for name in (
            "NoteSheetObservation",
            "RiskListObservation",
            "TextObservation",
            "TableObservation",
            "FieldObservation",
            "NoteSectionObservation",
            "NoteItemObservation",
            "ColumnTypeObservation",
            "DimensionObservation",
            "ScopeRuleObservation",
            "ColumnPlanObservation",
            "BeamPlanObservation",
            "SlabPlanObservation",
            "PilePlanObservation",
            "FoundationPlanObservation",
        )
    ),
    _object(
        "ElementPlanObservation",
        "L4",
        "observation_id",
        required_references=("document_context", "source_refs", "derivation_run_ref"),
        state_domain="observation_state",
        provenance_requirement="observation_and_derivation",
        coordinate_requirement="document_context_frame",
        maturity="abstract",
    ),
    _object(
        "WallPlanObservation",
        "L4",
        "observation_id",
        required_references=("document_context", "source_refs", "derivation_run_ref"),
        state_domain="observation_state",
        provenance_requirement="observation_and_derivation",
        coordinate_requirement="document_context_frame",
        maturity="extension",
    ),
    _object(
        "CandidateGroup",
        "L4",
        "candidate_group_id",
        required_references=(
            "observation_ref",
            "sheet_ref",
            "view_ref",
            "coordinate_frame_ref",
            "source_refs",
            "derivation_run_ref",
        ),
        optional_references=("view_placement_ref", "grid_system_ref"),
        state_domain="observation_state",
        provenance_requirement="observation_and_derivation",
        coordinate_requirement="source_and_building_frame_when_transformed",
    ),
    _object(
        "ColumnTypeBindingCandidate",
        "L4",
        "candidate_id",
        required_references=("column_type_observation_ref", "source_refs"),
        optional_references=("competing_candidate_refs",),
        state_domain="resolution_status",
        provenance_requirement="observation_and_derivation",
    ),
    _object(
        "SpecificationRuleCandidate",
        "L4",
        "rule_candidate_id",
        required_references=("note_item_ref", "source_refs", "derivation_run_ref"),
        provenance_requirement="observation_and_derivation",
    ),
    # L5: formal evidence, assertions, conflicts, and non-destructive decisions.
    _object(
        "SheetViewEvidence",
        "L5",
        "sheet_evidence_id",
        required_references=("sheet_ref", "view_ref", "source_refs"),
        provenance_requirement="source_anchor",
        coordinate_requirement="document_context_frame",
    ),
    _object(
        "EvidenceRelation",
        "L5",
        "evidence_relation_id",
        required_references=("sheet_ref", "view_ref", "source_record_ref"),
        optional_references=("occurrence_ref", "cad_object_ref"),
        provenance_requirement="source_anchor",
    ),
    _object(
        "Evidence",
        "L5",
        "evidence_id",
        required_references=("source_ref",),
        optional_references=("sheet_ref", "view_ref", "observation_ref"),
        provenance_requirement="formal_evidence",
    ),
    _object(
        "Assertion",
        "L5",
        "assertion_id",
        required_references=(
            "subject_ref",
            "evidence_refs",
            "observation_refs",
            "derivation_run_ref",
        ),
        optional_references=("human_decision_ref",),
        state_domain="assertion_status",
        provenance_requirement="assertion_evidence_chain",
    ),
    _object(
        "MaterialAssertion",
        "L5",
        "assertion_id",
        required_references=("subject_ref", "observation_refs", "source_refs"),
        state_domain="assertion_status",
        provenance_requirement="assertion_evidence_chain",
        note="document-stage compatibility form; canonical L5 form is Assertion",
    ),
    _object(
        "Conflict",
        "L5",
        "conflict_id",
        required_references=("subject_ref", "assertion_refs", "evidence_refs"),
        optional_references=("observation_refs",),
        state_domain="conflict_status",
        provenance_requirement="assertion_evidence_chain",
    ),
    _object(
        "ResolutionCandidate",
        "L5",
        "resolution_candidate_id",
        required_references=("subject_ref", "candidate_assertion_refs"),
        optional_references=("selected_assertion_ref", "decision_ref"),
        state_domain="resolution_status",
        provenance_requirement="assertion_evidence_chain",
    ),
    _object(
        "DerivationRun",
        "L5",
        "derivation_run_id",
        required_references=("input_refs",),
        provenance_requirement="derivation_record",
    ),
    _object(
        "HumanDecision",
        "L5",
        "decision_id",
        required_references=("subject_ref", "target_resolution_candidate_ref"),
        optional_references=("selected_assertion_ref", "supersedes_ref"),
        state_domain="decision_action",
        provenance_requirement="append_only_human_decision",
    ),
    _object(
        "AssertionAdoption",
        "L5",
        "assertion_adoption_id",
        required_references=("assertion_ref", "subject_ref"),
        optional_references=("resolution_candidate_ref", "decision_ref"),
        state_domain="assertion_adoption_status",
        provenance_requirement="non_destructive_resolution",
    ),
    _object(
        "PropertySelection",
        ("L5", "L6"),
        "property_selection_id",
        required_references=("subject_ref", "candidate_assertion_refs"),
        optional_references=(
            "resolution_candidate_ref",
            "selected_assertion_ref",
            "alternative_assertion_refs",
            "selected_evidence_refs",
            "conflict_refs",
            "decision_ref",
        ),
        state_domain="property_selection_status",
        provenance_requirement="non_destructive_resolution",
        note="authoritative L5-to-L6 property adoption interface",
    ),
    _object(
        "DecisionApplication",
        "L5",
        "decision_application_id",
        required_references=("decision_ref", "subject_ref"),
        optional_references=(
            "target_resolution_candidate_ref",
            "selected_assertion_ref",
            "property_selection_ref",
            "superseded_by_ref",
        ),
        state_domain="decision_application_status",
        provenance_requirement="non_destructive_resolution",
    ),
    # L6: canonical building objects. Abstract families are extension contracts.
    _object(
        "ElementType",
        "L6",
        "element_type_id",
        required_references=("building_ref", "property_selection_refs"),
        optional_references=("observation_refs", "assertion_refs", "evidence_refs"),
        state_domain="completeness_status",
        provenance_requirement="building_property_chain",
        maturity="abstract",
    ),
    _object(
        "ElementInstance",
        "L6",
        "element_instance_id",
        required_references=("building_ref", "element_type_ref", "property_selection_refs"),
        optional_references=("observation_refs", "assertion_refs", "evidence_refs"),
        state_domain="completeness_status",
        provenance_requirement="building_property_chain",
        coordinate_requirement="building_identity_not_raw_coordinate",
        maturity="abstract",
    ),
    _object(
        "ElementDesignSegment",
        "L6",
        "element_design_segment_id",
        required_references=("element_instance_ref", "element_type_ref", "building_ref"),
        optional_references=(
            "bottom_level_ref",
            "top_level_ref",
            "property_selection_refs",
            "observation_refs",
            "assertion_refs",
            "evidence_refs",
        ),
        state_domain="completeness_status",
        provenance_requirement="building_property_chain",
        coordinate_requirement="building_frame_and_level_scope",
        maturity="abstract",
    ),
    _object(
        "PropertyState",
        "L6",
        None,
        optional_references=("assertion_refs", "evidence_refs", "property_selection_ref"),
        state_domain="property_status",
        provenance_requirement="building_property_chain",
        maturity="embedded_value_object",
    ),
    _object(
        "ColumnType",
        "L6",
        "column_type_id",
        required_references=("building_ref", "observation_refs", "assertion_refs", "evidence_refs"),
        optional_references=("property_selection_refs",),
        state_domain="completeness_status",
        provenance_requirement="building_property_chain",
    ),
    _object(
        "ColumnRun",
        "L6",
        "column_run_id",
        required_references=("building_ref", "segment_refs", "observation_refs"),
        optional_references=(
            "coordinate_frame_ref",
            "assertion_refs",
            "evidence_refs",
            "property_selection_refs",
        ),
        state_domain="completeness_status",
        provenance_requirement="building_property_chain",
        coordinate_requirement="building_identity_not_raw_coordinate",
    ),
    _object(
        "ColumnDesignSegment",
        "L6",
        "column_design_segment_id",
        required_references=("column_run_ref", "column_type_ref", "building_ref"),
        optional_references=(
            "bottom_level_ref",
            "top_level_ref",
            "observation_refs",
            "assertion_refs",
            "evidence_refs",
            "property_selection_refs",
        ),
        state_domain="completeness_status",
        provenance_requirement="building_property_chain",
        coordinate_requirement="building_frame_and_level_scope",
    ),
    *(
        _object(
            name,
            "L6",
            identity,
            required_references=("building_ref",),
            optional_references=(
                "type_ref",
                "instance_ref",
                "observation_refs",
                "assertion_refs",
                "evidence_refs",
                "property_selection_refs",
            ),
            state_domain="completeness_status",
            provenance_requirement="building_property_chain",
            coordinate_requirement="building_identity_not_raw_coordinate",
            maturity="extension",
        )
        for name, identity in (
            ("BeamType", "beam_type_id"),
            ("BeamInstance", "beam_instance_id"),
            ("BeamDesignSegment", "beam_design_segment_id"),
            ("SlabType", "slab_type_id"),
            ("SlabInstance", "slab_instance_id"),
            ("WallType", "wall_type_id"),
            ("WallInstance", "wall_instance_id"),
            ("WallDesignSegment", "wall_design_segment_id"),
            ("FoundationType", "foundation_type_id"),
            ("FoundationInstance", "foundation_instance_id"),
        )
    ),
    _object(
        "WallRun",
        "L6",
        "wall_run_id",
        required_references=(
            "building_ref",
            "wall_type_ref",
            "candidate_group_ref",
            "source_entity_refs",
        ),
        optional_references=(
            "coordinate_frame_ref",
            "sheet_ref",
            "view_ref",
            "observation_refs",
            "assertion_refs",
            "evidence_refs",
            "conflict_refs",
            "property_selection_refs",
        ),
        state_domain="completeness_status",
        provenance_requirement="building_property_chain",
        coordinate_requirement="building_identity_not_raw_coordinate",
        maturity="extension",
        required_fact_fields=("thickness_mm", "measured_thickness_mm", "axis"),
        note=(
            "thickness_mm is the selected nominal wall thickness; "
            "measured_thickness_mm preserves the resolved leaf-pair measurement; "
            "axis preserves the resolved wall centerline. Required fact fields may "
            "be null only when their explicit property state is unresolved."
        ),
    ),
    _object(
        "OpeningType",
        "L6",
        "opening_type_id",
        required_references=("building_ref",),
        optional_references=(
            "observation_refs",
            "assertion_refs",
            "evidence_refs",
            "conflict_refs",
            "property_selection_refs",
        ),
        state_domain="completeness_status",
        provenance_requirement="building_property_chain",
        maturity="extension",
        note="physical void type independent of door or window marks",
    ),
    _object(
        "OpeningInstance",
        "L6",
        "opening_instance_id",
        required_references=(
            "building_ref",
            "opening_type_ref",
            "candidate_group_ref",
            "source_entity_refs",
        ),
        optional_references=(
            "host_wall_ref",
            "coordinate_frame_ref",
            "sheet_ref",
            "view_ref",
            "observation_refs",
            "assertion_refs",
            "evidence_refs",
            "conflict_refs",
            "property_selection_refs",
        ),
        state_domain="completeness_status",
        provenance_requirement="building_property_chain",
        coordinate_requirement="building_identity_not_raw_coordinate",
        maturity="extension",
        note=(
            "voids_wall is OpeningInstance to wall; fills_opening is door or "
            "window instance to OpeningInstance"
        ),
    ),
    _object(
        "Space",
        "L6",
        "space_id",
        required_references=("building_ref", "boundary_wall_refs", "evidence_refs"),
        optional_references=(
            "storey_ref",
            "boundary_opening_refs",
            "coordinate_frame_ref",
            "view_ref",
            "property_selection_refs",
        ),
        state_domain="completeness_status",
        provenance_requirement="building_property_chain",
        coordinate_requirement="building_frame_and_level_scope",
        maturity="extension",
        required_fact_fields=(
            "boundary_kind",
            "boundary",
            "reference_area_m2",
        ),
        note=(
            "minimal bounded plan cell; boundary_kind is always "
            "wall_centerline_reference_boundary in this channel; "
            "reference_area_m2 is not net, usable, gross, building, or "
            "chargeable area; missing room labels keep space_kind unresolved"
        ),
    ),
    _object(
        "PileType",
        "L6",
        "pile_type_id",
        required_references=(
            "building_ref",
            "observation_refs",
            "assertion_refs",
            "evidence_refs",
            "conflict_refs",
        ),
        optional_references=("property_selection_refs",),
        state_domain="completeness_status",
        provenance_requirement="building_property_chain",
    ),
    _object(
        "PileInstance",
        "L6",
        "pile_instance_id",
        required_references=(
            "building_ref",
            "pile_type_ref",
            "candidate_group_ref",
            "source_entity_refs",
            "observation_refs",
            "assertion_refs",
            "evidence_refs",
            "conflict_refs",
        ),
        optional_references=(
            "coordinate_frame_ref",
            "sheet_ref",
            "view_ref",
            "property_selection_refs",
        ),
        state_domain="completeness_status",
        provenance_requirement="building_property_chain",
        coordinate_requirement="building_identity_not_raw_coordinate",
    ),
    _object(
        "PileCapType",
        "L6",
        "pile_cap_type_id",
        required_references=(
            "building_ref",
            "observation_refs",
            "assertion_refs",
            "evidence_refs",
            "conflict_refs",
        ),
        optional_references=("property_selection_refs",),
        state_domain="completeness_status",
        provenance_requirement="building_property_chain",
    ),
    _object(
        "PileCapInstance",
        "L6",
        "pile_cap_instance_id",
        required_references=(
            "building_ref",
            "pile_cap_type_ref",
            "candidate_group_ref",
            "source_entity_refs",
            "observation_refs",
            "assertion_refs",
            "evidence_refs",
            "conflict_refs",
        ),
        optional_references=(
            "coordinate_frame_ref",
            "sheet_ref",
            "view_ref",
            "pile_instance_refs",
            "property_selection_refs",
        ),
        state_domain="completeness_status",
        provenance_requirement="building_property_chain",
        coordinate_requirement="building_identity_not_raw_coordinate",
    ),
    _object(
        "BuildingRelation",
        "L6",
        "relation_id",
        required_references=("source_ref", "target_ref"),
        optional_references=("assertion_refs", "evidence_refs"),
        provenance_requirement="building_property_chain",
    ),
    _object(
        "BuildingObjectBinding",
        "L6",
        "binding_id",
        required_references=("candidate_group_ref", "building_object_ref"),
        optional_references=("observation_ref", "type_ref", "segment_ref"),
        state_domain="materialization_status",
        provenance_requirement="building_property_chain",
        note="element-specific *_ref fields are compatibility aliases for building_object_ref",
    ),
    _object(
        "FoundationObjectBinding",
        "L6",
        "binding_id",
        required_references=(
            "candidate_group_ref",
            "type_ref",
            "instance_ref",
            "assertion_refs",
            "conflict_refs",
        ),
        optional_references=("observation_ref",),
        state_domain="materialization_status",
        provenance_requirement="building_property_chain",
    ),
    # L7: reference-only parameterization and compiled artifacts.
    _object(
        "Profile",
        "L7",
        "profile_id",
        required_references=("building_object_refs",),
        optional_references=("assertion_refs", "evidence_refs"),
        state_domain="geometry_parameter_status",
        provenance_requirement="building_object_chain",
        coordinate_requirement="canonical_meters_with_source_value",
    ),
    _object(
        "Placement",
        "L7",
        "placement_id",
        required_references=("building_object_ref",),
        optional_references=("coordinate_frame_ref", "assertion_refs", "evidence_refs"),
        state_domain="geometry_parameter_status",
        provenance_requirement="building_object_chain",
        coordinate_requirement="canonical_meters_with_frame",
    ),
    _object(
        "ParametricGeometry",
        "L7",
        "parametric_geometry_id",
        required_references=("building_object_ref", "placement_ref"),
        optional_references=(
            "profile_ref",
            "type_ref",
            "run_ref",
            "geometry_artifact_ref",
            "assertion_refs",
            "evidence_refs",
        ),
        state_domain="geometry_parameter_status",
        provenance_requirement="building_object_chain",
        coordinate_requirement="canonical_meters_with_frame",
        note="column_run_ref and column_type_ref are element-specific compatibility aliases",
    ),
    _object(
        "BuildingDSLOperation",
        "L7",
        "operation_id",
        required_references=("object_ref", "source_object_refs"),
        state_domain="geometry_parameter_status",
        provenance_requirement="building_object_chain",
    ),
    _object(
        "GeometryArtifact",
        "L7",
        "geometry_artifact_id",
        required_references=("object_refs",),
        state_domain="geometry_artifact_status",
        provenance_requirement="building_object_chain",
        note="missing vertical parameters prohibit fabricated 3D nodes",
    ),
    # L8: compact, bounded, reference-only LLM context.
    _object(
        "CompactCard",
        "L8",
        "card_id",
        required_references=("subject_ref", "relation_refs", "evidence_refs"),
        state_domain="information_status",
        provenance_requirement="context_reference_only",
        maturity="abstract",
    ),
    *(
        _object(
            name,
            "L8",
            "card_id",
            required_references=("subject_ref", "relation_refs", "evidence_refs"),
            state_domain="information_status",
            provenance_requirement="context_reference_only",
        )
        for name in (
            "ProjectCard",
            "SheetCard",
            "ViewCard",
            "ColumnObjectCard",
            "ObjectCard",
        )
    ),
    *(
        _object(
            name,
            "L8",
            "card_id",
            required_references=("subject_ref", "relation_refs", "evidence_refs"),
            state_domain="information_status",
            provenance_requirement="context_reference_only",
            maturity="extension",
        )
        for name in ("BeamObjectCard", "SlabObjectCard")
    ),
    _object(
        "WallObjectCard",
        "L8",
        "card_id",
        required_references=("subject_ref", "relation_refs", "evidence_refs"),
        state_domain="information_status",
        provenance_requirement="context_reference_only",
        maturity="extension",
        required_fact_fields=(
            "nominal_thickness_mm",
            "measured_thickness_mm",
            "axis",
        ),
    ),
    _object(
        "RegionCard",
        "L8",
        "card_id",
        required_references=("subject_ref", "relation_refs", "evidence_refs"),
        state_domain="information_status",
        provenance_requirement="context_reference_only",
        required_fact_fields=(
            "sheet_ref",
            "view_ref",
            "parent_region_ref",
            "region_type",
            "bbox",
            "bbox_basis",
            "contained_object_counts",
        ),
    ),
    _object(
        "TableCard",
        "L8",
        "card_id",
        required_references=("subject_ref", "relation_refs", "evidence_refs"),
        state_domain="information_status",
        provenance_requirement="context_reference_only",
        required_fact_fields=(
            "sheet_ref",
            "view_ref",
            "region_ref",
            "drawing_number",
            "table_type",
            "row_count",
            "column_count",
            "structure_status",
            "table_observation_ref",
            "field_observation_count",
        ),
    ),
    *(
        _object(
            name,
            "L8",
            "card_id",
            required_references=("subject_ref", "relation_refs", "evidence_refs"),
            state_domain="information_status",
            provenance_requirement="context_reference_only",
            required_fact_fields=(
                "element_family",
                "type_ref",
                "building_ref",
                "candidate_group_ref",
                "member_marks",
                "designations",
                "grid_location",
                "placement",
                "coordinate_frame_ref",
                "sheet_ref",
                "drawing_number",
                "view_ref",
                "profile",
                "material",
                "observation_refs",
                "assertion_refs",
                "conflict_refs",
                "property_selections",
                "decision_applications",
                "parameter_requirements",
                "missing_parameters",
                "completeness_status",
                "parametric_geometry_ref",
                "geometry_status",
            ),
        )
        for name in ("PileObjectCard", "PileCapObjectCard")
    ),
    _object(
        "EvidenceCard",
        "L8",
        "evidence_id",
        required_references=("source_ref",),
        optional_references=("sheet_ref", "view_ref", "observation_ref"),
        provenance_requirement="context_reference_only",
    ),
    _object(
        "QueryPlan",
        "L8",
        "query_plan_id",
        required_references=("selected_card_refs",),
        provenance_requirement="context_reference_only",
    ),
    _object(
        "ContextPack",
        "L8",
        "context_pack_id",
        required_references=("query_plan_ref", "card_refs", "evidence_refs"),
        state_domain="information_status",
        provenance_requirement="context_reference_only",
        note="embedded query_plan/cards/evidence are 0.3 compatibility projections",
    ),
    _object(
        "SemanticProposal",
        "L8",
        "semantic_proposal_id",
        required_references=("evidence_refs", "derivation_run_ref"),
        state_domain="proposal_status",
        provenance_requirement="llm_proposal_only",
        note="may create candidates but never mutates L0/L1 or materializes L6",
    ),
)


_LAYER_META: tuple[tuple[str, str, str], ...] = (
    ("L0", "Artifact", "输入制品是什么"),
    ("L1", "TypedSourceFact", "解析器实际读取了什么"),
    ("L2", "DocumentGraph", "图纸集包含哪些文档对象"),
    ("L3", "SpatialBackbone", "各张图如何映射到同一建筑空间"),
    ("L4", "Observation", "某个视图、表格或说明表达了什么"),
    ("L5", "AssertionResolution", "多个观察共同支持什么结论"),
    ("L6", "BuildingModel", "建筑中有哪些规范语义对象"),
    ("L7", "ParametricGeometry", "如何把建筑对象编译成三维和交换制品"),
    ("L8", "ContextAndQuery", "如何让 LLM 有限、可追溯地使用项目数据"),
)


LAYERS: tuple[dict[str, Any], ...] = tuple(
    {
        "layer_id": layer_id,
        "name": name,
        "question": question,
        "object_types": [
            item["object_type"]
            for item in OBJECT_CONTRACTS
            if layer_id in item["layer_ids"]
        ],
    }
    for layer_id, name, question in _LAYER_META
)


STATE_DOMAINS: tuple[dict[str, Any], ...] = (
    {
        "domain": "immutability_status",
        "values": ["content_addressed"],
        "rule": "an ArtifactRevision is identified by immutable source content",
    },
    {
        "domain": "source_presence_status",
        "values": ["multi_engine", "libredwg_only", "objectarx_only"],
        "rule": "reports parser-engine presence and never implies semantic correctness",
    },
    {
        "domain": "source_corroboration_status",
        "values": ["corroborated", "libredwg_only", "objectarx_only"],
        "rule": "reports whether a source relation is present in one or both parser exports",
    },
    {
        "domain": "document_structure_status",
        "values": ["structured", "candidate"],
        "rule": "candidate document structure remains distinct from a structured table",
    },
    {
        "domain": "materialization_status",
        "values": [
            "materialized_with_explicit_property_states",
            "materialized_provisional_with_missing_parameter_state",
        ],
        "rule": "materialization preserves explicit missing and provisional property states",
    },
    {
        "domain": "semantic_state",
        "values": [
            "confirmed",
            "candidate_high",
            "candidate_low",
            "partial",
            "conflict",
            "unknown",
            "missing",
            "unresolved",
            "unsupported",
            "requires_human_decision",
        ],
        "rule": "semantic uncertainty; never use confidence alone as a substitute",
    },
    {
        "domain": "completeness_status",
        "values": [
            "complete",
            "partial",
            "conflict",
            "unresolved",
            "unresolved_profile",
            "unresolved_placement",
            "unresolved_vertical_range",
            "partial_vertical",
            "partial_scope",
            "provisional_parameters_incomplete",
            "unsupported",
        ],
        "rule": (
            "describes information coverage, not correctness; detailed unresolved values "
            "remain machine-readable reasons within the same domain"
        ),
    },
    {
        "domain": "property_status",
        "values": ["adopted", "missing", "conflict", "unresolved", "unsupported"],
        "rule": "every L6 semantic property carries its own state and provenance",
    },
    {
        "domain": "evidence_ladder_state",
        "values": [
            "evidenced_direct",
            "evidenced_feature",
            "evidenced_cross_sheet_invariance",
            "propagated_cross_sheet",
            "provisional_decode",
            "provisional",
            "convention_inferred",
            "unknown",
            "undecodable",
        ],
        "rule": (
            "evidence ladder rungs; higher rungs require geometric or bitstream "
            "cross-validation and never silently fall back to drawing convention"
        ),
    },
    {
        "domain": "observation_state",
        "values": [
            "observed",
            "candidate_high",
            "candidate_low",
            "partial",
            "unknown",
            "unresolved",
            "unsupported",
        ],
        "rule": "an observation is a document expression and is never an adopted object fact",
    },
    {
        "domain": "assertion_status",
        "values": ["proposed", "adopted_by_rule", "adopted_by_human", "superseded"],
        "rule": "assertion source records remain immutable; adoption is recorded separately",
    },
    {
        "domain": "conflict_status",
        "values": ["unresolved", "requires_human_decision", "resolved_with_retained_alternatives"],
        "rule": "resolution never deletes the competing assertions",
    },
    {
        "domain": "resolution_status",
        "values": [
            "single_supported_value",
            "conflicting_values",
            "unresolved",
            "human_selected_assertion",
            "human_explicit_value",
            "human_kept_unresolved",
            "human_decision_requires_reconfirmation",
            "human_decision_not_applied",
        ],
        "rule": "selected_assertion_ref is nullable and alternatives are retained",
    },
    {
        "domain": "decision_action",
        "values": ["selected_assertion", "explicit_value", "keep_unresolved"],
        "rule": "append-only human action; explicit values are human input, not drawing evidence",
    },
    {
        "domain": "property_selection_status",
        "values": [
            "adopted_by_human",
            "adopted_automatic",
            "unresolved_by_human",
            "requires_human_reconfirmation",
            "conflict",
            "unresolved",
        ],
        "rule": "authoritative L5-to-L6 selection state",
    },
    {
        "domain": "assertion_adoption_status",
        "values": [
            "adopted_by_human",
            "adopted_automatic",
            "corroborating_assertion",
            "retained_alternative",
            "retained_unresolved_by_human",
            "retained_pending_reconfirmation",
            "retained_unresolved",
            "unscoped_proposed",
        ],
        "rule": "records use of an assertion without mutating that assertion",
    },
    {
        "domain": "decision_application_status",
        "values": ["applied", "requires_reconfirmation", "not_applied", "superseded", "not_current"],
        "rule": "stale decisions are visible and are never silently re-applied",
    },
    {
        "domain": "source_readiness_state",
        "values": [
            "typed_semantic_ready",
            "opaque_preserved",
            "private_or_proxy",
            "canonical_type_variant",
            "semantic_variant",
            "geometry_variant",
            "geometry_not_comparable",
            "single_engine",
        ],
        "rule": "capability/readiness is not semantic confidence",
    },
    {
        "domain": "coordinate_unit_status",
        "values": ["declared", "resolved_from_evidence", "unitless", "unknown_code", "unresolved"],
        "rule": "no numeric conversion is permitted while unit status is unitless or unresolved",
    },
    {
        "domain": "coordinate_mapping_status",
        "values": ["resolved", "partial", "unresolved", "conflict"],
        "rule": "a transform requires source frame, target frame, unit basis, and evidence",
    },
    {
        "domain": "information_status",
        "values": ["complete", "described", "partial", "conflict", "unresolved", "unsupported", "unknown"],
        "rule": "cards inherit upstream state and never hide missing parameters or conflicts",
    },
    {
        "domain": "geometry_parameter_status",
        "values": [
            "parameterized",
            "parameters_incomplete",
            "partial",
            "missing",
            "conflict",
            "unresolved",
            "unresolved_profile",
            "unresolved_placement",
            "unresolved_vertical_range",
            "unsupported",
        ],
        "rule": "partial geometry remains explicit and is not promoted to a fabricated solid",
    },
    {
        "domain": "geometry_artifact_status",
        "values": [
            "compiled",
            "partial",
            "not_generated_missing_parameters",
            "no_renderable_segments",
            "unsupported",
        ],
        "rule": "an artifact exists only for geometry that can actually be compiled",
    },
    {
        "domain": "proposal_status",
        "values": ["resolved", "ambiguous", "conflict", "unknown", "unsupported"],
        "rule": "LLM output remains a proposal until deterministic resolution adopts it",
    },
)


REFERENCE_POLICY: dict[str, Any] = {
    "id_rule": "every cross-object reference resolves through the project object dictionary",
    "suffix_rule": "single ID references end in _ref and ID arrays end in _refs",
    "source_anchor_rule": (
        "L0-L4 direct parser provenance uses source_ref/source_refs containing SourceAnchor; "
        "it does not use evidence_refs"
    ),
    "formal_evidence_rule": (
        "L5-L8 evidence_ref/evidence_refs contain only Evidence IDs; source payloads are not expanded"
    ),
    "semantic_chain_rule": (
        "L6 properties reference PropertySelection or Assertion plus Evidence; L7 references L6; "
        "L8 references subjects and compact EvidenceCard records"
    ),
    "large_payload_rule": "large entity, mesh, and vertex collections are chunked and referenced",
    "no_duplicate_expansion_rule": "objects, layers, blocks, materials, and properties are referenced once",
    "compatibility_aliases": {
        "artifact_revision_id_as_foreign_key": "artifact_revision_ref",
        "coordinate_frame_id_as_foreign_key": "coordinate_frame_ref",
        "source_record_id_as_foreign_key": "source_record_ref",
        "source_registry_object_id_as_foreign_key": "source_registry_object_ref",
        "sheet_id_as_foreign_key": "sheet_ref",
        "view_id_as_foreign_key": "view_ref",
        "L2_L4_evidence_refs_containing_source_ids": "source_refs",
        "DocumentRelation.evidence_refs_containing_source_anchors": "source_refs",
    },
}


COORDINATE_UNIT_POLICY: dict[str, Any] = {
    "frame_rule": "every point, bbox, profile, placement, and transform resolves a CoordinateFrame",
    "frame_kinds": [
        "dwg_native_wcs",
        "sheet_local",
        "view_local",
        "building_local",
        "project_global",
    ],
    "shared_coordinate_frame_rule": (
        "CoordinateFrame is shared infrastructure: dwg_native_wcs belongs to L1 provenance; "
        "building_local/project_global belongs to L3 spatial semantics"
    ),
    "source_coordinate_rule": "L1-L4 retain source numeric values and declared or unresolved source units",
    "canonical_parameter_rule": (
        "L6-L7 normalized lengths use meters and field suffix _m; normalized angles use radians"
    ),
    "unitless_rule": "unitless or unresolved DWG coordinates must not be silently interpreted as millimeters",
    "conversion_rule": (
        "every conversion records source_value, source_unit, target_unit, scale, and resolution basis"
    ),
    "bbox_rule": "bbox values inherit an explicit containing coordinate_frame_ref and length-unit status",
    "transform_rule": (
        "ViewPlacement records source_frame_ref, target_frame_ref, matrix, unit status, and evidence basis"
    ),
    "identity_rule": (
        "building object identity uses Building plus grid/offset/level scope; raw DWG coordinates alone "
        "never define global identity"
    ),
    "canonical_units": {"length": "m", "profile_parameters": "m", "angle": "rad"},
}


PROVENANCE_POLICY: dict[str, Any] = {
    "chain": [
        "L8 ContextPack or Card",
        "L7 ParametricGeometry or GeometryArtifact",
        "L6 BuildingObject and PropertyState",
        "L5 PropertySelection, Assertion, Conflict, and Evidence",
        "L4 Observation",
        "L2 Sheet, View, Region, Table, or Annotation",
        "L1 SourceRecord and raw_ref",
        "L0 ArtifactRevision and DrawingArtifact",
    ],
    "semantic_property_rule": (
        "every adopted L6 property carries selection/assertion refs, evidence refs, alternatives, and state"
    ),
    "derivation_rule": (
        "rules and LLM calls create DerivationRun records and append outputs; they never overwrite L0-L4"
    ),
    "human_rule": (
        "HumanDecision is append-only; PropertySelection is the L5-to-L6 interface; competing assertions remain"
    ),
    "llm_rule": (
        "LLM may emit SemanticProposal, Observation candidates, or Assertion candidates only"
    ),
}


UNKNOWN_CONFLICT_POLICY: dict[str, Any] = {
    "null_rule": "null means no adopted value; it never means a confirmed default",
    "unknown": "no supported value is currently known; retain the source anchors",
    "missing": "a parameter required for the requested downstream use is absent",
    "unresolved": "one or more viable candidates exist but no value is adopted",
    "conflict": "two or more supported values cannot be adopted together; retain every assertion and evidence link",
    "unsupported": "the current adapter or semantic module lacks capability; preserve opaque/raw content",
    "alternatives_rule": "candidate and alternative values remain addressable after adoption",
    "human_explicit_value_rule": (
        "an explicit human value has provenance_kind human_input and carries no fabricated drawing evidence"
    ),
    "geometry_rule": (
        "missing vertical parameters may still yield a 2D Profile, Placement, and BuildingDSL intent, "
        "but never a fabricated three-dimensional solid or GLB node"
    ),
    "card_rule": "L8 cards surface conflict_refs and missing_parameters instead of composing substitute values",
}


IDENTITY_VERSION_POLICY: dict[str, Any] = {
    "schema_version": SCHEMA_VERSION,
    "version_rule": "every formal record and manifest in one generated package uses the same schema_version",
    "mixed_version_rule": "0.1.0 and 0.3.0 records must not be mixed in a newly generated 0.3 package",
    "layer_manifest_rule": (
        "each generated layer directory owns one manifest.json and declares its package_kind"
    ),
    "project_manifest_rule": (
        "the root manifest has package_kind cdm-ir-project and references layer manifests without "
        "duplicating their canonical records"
    ),
    "semantic_contract_manifest_rule": (
        "contracts/manifest.json has package_kind cdm-ir-semantic-contract and describes the shared "
        "catalog rather than the compiled project result"
    ),
    "object_identity_rule": "stable namespaced object ID plus revision plus content_hash",
    "hash_rule": "content_hash excludes object identity, revision, and content_hash itself",
    "source_identity_rule": "ArtifactRevision plus persistent CAD identity; Handle alone is not global identity",
    "document_identity_rule": "drawing number is an attribute; it is not a global Sheet ID",
    "building_identity_rule": "member mark is an attribute; it is not a global building-object ID",
    "semantic_hash_rule": (
        "content_hash, semantic_content_hash, and geometry_hash have distinct meanings and are never overwritten"
    ),
}


RELATION_FAMILIES: tuple[dict[str, Any], ...] = (
    {
        "family": "artifact_provenance",
        "relations": ["has_revision", "has_raw_export", "derived_from"],
    },
    {
        "family": "source_identity",
        "relations": [
            "represented_by_engine_record",
            "same_source_object",
            "semantically_equivalent",
            "engine_variant",
            "contains_entity",
        ],
    },
    {
        "family": "document_graph",
        "relations": [
            "has_sheet",
            "has_view",
            "contains_region",
            "contains_table",
            "has_cell",
            "contains_annotation",
            "references_sheet",
            "has_note_section",
            "contains_note_section",
            "has_note_item",
            "has_rule_candidate",
        ],
    },
    {
        "family": "spatial_graph",
        "relations": [
            "contains_building",
            "contains_storey",
            "uses_grid_system",
            "contains_axis",
            "defines_intersection",
            "placed_in",
        ],
    },
    {
        "family": "semantic_provenance",
        "relations": [
            "observed_in",
            "supported_by",
            "contradicted_by",
            "resolved_by",
            "adopted_by",
            "materializes",
        ],
    },
    {
        "family": "building_graph",
        "relations": [
            "instance_of",
            "has_design_segment",
            "located_at_grid",
            "spans_level_scope",
            "supported_by_observation",
            "connects_to",
            "voids_wall",
            "fills_opening",
            "bounded_by_wall",
            "has_boundary_opening",
            "belongs_to_storey",
            "opening_connects_space",
            "supported_by_pile",
            "belongs_to_pile_cap",
        ],
    },
    {
        "family": "geometry_and_context",
        "relations": [
            "has_profile",
            "has_placement",
            "compiled_to",
            "card_describes",
            "context_includes",
        ],
    },
)


STRUCTURAL_FAMILIES: tuple[dict[str, Any], ...] = (
    {
        "family": "column",
        "required_chain": [
            "ColumnPlanObservation",
            "ColumnType",
            "ColumnRun",
            "ColumnDesignSegment",
            "ParametricGeometry",
            "ColumnObjectCard",
        ],
    },
    {
        "family": "beam",
        "required_chain": [
            "BeamPlanObservation",
            "BeamType",
            "BeamInstance",
            "BeamDesignSegment",
            "ParametricGeometry",
            "BeamObjectCard",
        ],
    },
    {
        "family": "slab",
        "required_chain": [
            "SlabPlanObservation",
            "SlabType",
            "SlabInstance",
            "ParametricGeometry",
            "SlabObjectCard",
        ],
    },
    {
        "family": "wall",
        "required_chain": [
            "WallPlanObservation",
            "WallType",
            "WallRun",
            "ParametricGeometry",
            "WallObjectCard",
        ],
    },
    {
        "family": "pile",
        "required_chain": [
            "PilePlanObservation",
            "PileType",
            "PileInstance",
            "ParametricGeometry",
            "PileObjectCard",
        ],
        "true_3d_required_parameters": ["head_elevation", "toe_elevation_or_length"],
    },
    {
        "family": "pile_cap",
        "required_chain": [
            "FoundationPlanObservation",
            "PileCapType",
            "PileCapInstance",
            "ParametricGeometry",
            "PileCapObjectCard",
        ],
        "true_3d_required_parameters": ["top_elevation", "thickness_or_bottom_elevation"],
    },
)


SCHEMA_REFERENCES: dict[str, str] = {
    "common_definitions": "schemas/cdm-ir-common.schema.json",
    "semantic_contract": "schemas/cdm-ir-semantic-contract.schema.json",
    "human_decision_resolution": "schemas/human-decision-resolution.schema.json",
    "compact_card": "schemas/compact-card.schema.json",
    "semantic_proposal": "schemas/semantic-proposal.schema.json",
}
