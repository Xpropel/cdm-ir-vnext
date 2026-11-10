"""LLM-callable, read-mostly adapters over the authoritative vNext View layer.

The adapters expose references and closed descriptors only.  ViewService and the
optional artifact renderer are server-bound; callers cannot provide callables,
paths, commands, or rendered payloads.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol

from jsonschema import Draft202012Validator

from cdm_ir.kernel.contracts import RecordScope
from cdm_ir.preview.shower3d_scope import SCENE_SCOPE_PATTERN
from cdm_ir.views import DescriptorService, GroundedAnswerService, ViewService

from .envelope import VIEW_DATA_PROPERTIES, envelope_output_schema
from .models import CapabilitySpec
from .registry import CapabilityRegistry


JSON_SCHEMA = "https://json-schema.org/draft/2020-12/schema"
VIEW_SCOPE_FIELDS = (
    "project_ref", "drawing_ref", "sheet_ref", "region_ref",
    "building_ref", "storey_ref", "discipline",
)
FORMAL_CAPABILITIES = frozenset({
    "view.object.card", "view.object.properties", "view.object.relations",
    "view.object.documents", "view.evidence.trace", "view.governance.summary",
    "view.answer.citations", "view.2d.descriptor", "view.3d.readiness",
    "view.render.request", "view.render.scene", "view.export.request",
})


def _closed_schema(required: tuple[str, ...], properties: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "$schema": JSON_SCHEMA,
        "type": "object",
        "additionalProperties": False,
        "required": list(required),
        "properties": dict(properties),
    }


EMPTY_INPUT_SCHEMA = _closed_schema((), {})
REVISION_INPUT_SCHEMA = _closed_schema(
    ("object_revision_ref",),
    {"object_revision_ref": {"type": "string", "minLength": 1}},
)
DRAFT_INPUT_SCHEMA = _closed_schema(
    ("stable_key", "preview"),
    {
        "stable_key": {"type": "string", "minLength": 1},
        "preview": {"const": True},
    },
)
EVIDENCE_INPUT_SCHEMA = _closed_schema(
    ("object_revision_ref", "evidence_ref"),
    {
        "object_revision_ref": {"type": "string", "minLength": 1},
        "evidence_ref": {"type": "string", "minLength": 1},
    },
)
RENDER_INPUT_SCHEMA = _closed_schema(
    ("object_revision_ref", "dimension", "format"),
    {
        "object_revision_ref": {"type": "string", "minLength": 1},
        "dimension": {"enum": ["2d", "3d"]},
        "format": {"enum": ["png", "svg", "pdf", "glb", "html"]},
    },
)
SCENE_RENDER_INPUT_SCHEMA = _closed_schema(
    ("scene_scope", "format"),
    {
        "scene_scope": {"type": "string", "pattern": SCENE_SCOPE_PATTERN},
        "format": {"const": "html"},
    },
)
EXPORT_INPUT_SCHEMA = _closed_schema(
    ("object_revision_ref", "export_kind", "format"),
    {
        "object_revision_ref": {"type": "string", "minLength": 1},
        "export_kind": {
            "enum": ["object_card", "evidence_report", "relation_graph"]
        },
        "format": {"enum": ["json", "csv", "pdf"]},
    },
)

_REFS = {
    "type": "array", "uniqueItems": True,
    "items": {"type": "string", "minLength": 1},
}
_JSON_VALUE: dict[str, Any] = {}
_ENTRY_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "entry_kind", "record_ref", "name", "value", "state",
        "evidence_refs", "related_refs",
    ],
    "properties": {
        "entry_kind": {"type": "string", "minLength": 1},
        "record_ref": {"type": ["string", "null"]},
        "name": {"type": ["string", "null"]},
        "value": _JSON_VALUE,
        "state": {"type": "string", "minLength": 1},
        "evidence_refs": _REFS,
        "related_refs": _REFS,
    },
}
VIEW_TOOL_OUTPUT_SCHEMA = _closed_schema(
    (
        "capability_id", "status", "preview", "object_revision_refs",
        "evidence_refs", "artifact_refs", "warnings", "view_descriptor",
    ),
    {
        "capability_id": {"type": "string", "pattern": "^view\\."},
        "status": {"type": "string", "minLength": 1},
        "preview": {"type": "boolean"},
        "object_revision_refs": _REFS,
        "evidence_refs": _REFS,
        "artifact_refs": _REFS,
        "warnings": {
            "type": "array", "items": {"type": "string", "minLength": 1}
        },
        "view_descriptor": {
            "type": "object",
            "additionalProperties": False,
            "required": ["descriptor_kind", "subject_refs", "entries"],
            "properties": {
                "descriptor_kind": {"type": "string", "minLength": 1},
                "subject_refs": _REFS,
                "entries": {"type": "array", "items": _ENTRY_SCHEMA},
            },
        },
    },
)


VIEW_COMPONENT_INVENTORY: tuple[dict[str, str], ...] = (
    {"component": "canonical_object_browser", "coverage": "direct", "capability_id": "view.object.browse"},
    {"component": "canonical_object_card", "coverage": "direct", "capability_id": "view.object.card"},
    {"component": "property_presenter", "coverage": "direct", "capability_id": "view.object.properties"},
    {"component": "relation_presenter", "coverage": "direct", "capability_id": "view.object.relations"},
    {"component": "document_binding_presenter", "coverage": "direct", "capability_id": "view.object.documents"},
    {"component": "evidence_trace_presenter", "coverage": "direct", "capability_id": "view.evidence.trace"},
    {"component": "issue_and_governance_presenter", "coverage": "direct", "capability_id": "view.governance.summary"},
    {"component": "workspace_draft_presenter", "coverage": "direct", "capability_id": "view.draft.preview"},
    {"component": "answer_and_citation_presenter", "coverage": "direct", "capability_id": "view.answer.citations"},
    {"component": "2d_descriptor_presenter", "coverage": "direct", "capability_id": "view.2d.descriptor"},
    {"component": "3d_readiness_presenter", "coverage": "direct", "capability_id": "view.3d.readiness"},
    {"component": "geometry_binding_presenter", "coverage": "composite", "capability_id": "view.3d.readiness"},
    {"component": "deterministic_render_presenter", "coverage": "direct", "capability_id": "view.render.request"},
    {"component": "scene_render_presenter", "coverage": "direct", "capability_id": "view.render.scene"},
    {"component": "deterministic_export_presenter", "coverage": "direct", "capability_id": "view.export.request"},
)


class DeterministicArtifactRenderer(Protocol):
    """Server-owned renderer.  It returns an artifact reference, never content."""

    def request(
        self, *, request_kind: str, descriptor: Mapping[str, Any], format: str
    ) -> Mapping[str, Any]:
        """Return exactly artifact_ref, status, and warnings."""


def _spec(
    capability_id: str,
    purpose: str,
    input_schema: Mapping[str, Any],
    *,
    read_only: bool = True,
    failure_modes: tuple[str, ...] = (),
    timeout_seconds: float = 10.0,
) -> CapabilitySpec:
    return CapabilitySpec(
        capability_id=capability_id,
        version="1.0.0",
        category="view",
        discipline="common",
        purpose=purpose,
        input_schema=input_schema,
        output_schema=envelope_output_schema(VIEW_DATA_PROPERTIES),
        scopes=VIEW_SCOPE_FIELDS,
        prerequisites=("canonical_ledger",),
        consumes=("CanonicalObjectRevision", "GroundFact"),
        emits=("ArtifactRequest",) if not read_only else ("ViewDescriptor",),
        read_only=read_only,
        deterministic=True,
        idempotent=True,
        concurrency_safe=True,
        risk="low",
        timeout_seconds=timeout_seconds,
        validators=(
            "view.closed_schema", "view.current_canonical_revision",
            "view.scope", "view.no_media_payload",
        ),
        invalidation=("canonical_revision", "ground_revision", "governance_revision"),
        failure_modes=(
            "unknown_reference", "scope_denied", "stale_or_incomplete_revision",
            "evidence_closure_failed", *failure_modes,
        ),
        evidence_requirements=("closed_canonical_revision", "closed_evidence_refs"),
        derivation_outputs=("ArtifactReference",) if not read_only else ("ViewDescriptor",),
    )


def view_capability_specs() -> tuple[CapabilitySpec, ...]:
    definitions = (
        ("view.object.browse", "browse current accepted canonical revisions", EMPTY_INPUT_SCHEMA, True, ()),
        ("view.object.card", "read a canonical object card", REVISION_INPUT_SCHEMA, True, ()),
        ("view.object.properties", "read properties from one canonical revision", REVISION_INPUT_SCHEMA, True, ()),
        ("view.object.relations", "read relations from one canonical revision", REVISION_INPUT_SCHEMA, True, ()),
        ("view.object.documents", "read document bindings from one canonical revision", REVISION_INPUT_SCHEMA, True, ()),
        ("view.evidence.trace", "trace evidence closed by one canonical revision", EVIDENCE_INPUT_SCHEMA, True, ()),
        ("view.governance.summary", "read issues and decisions for one canonical revision", REVISION_INPUT_SCHEMA, True, ()),
        ("view.draft.preview", "explicitly preview a non-canonical Workspace draft", DRAFT_INPUT_SCHEMA, True, ("preview_required",)),
        ("view.answer.citations", "read grounded answer facts and exact citations", REVISION_INPUT_SCHEMA, True, ("answer_publication_rejected",)),
        ("view.2d.descriptor", "read deterministic 2D readiness references", REVISION_INPUT_SCHEMA, True, ("geometry_not_ready",)),
        ("view.3d.readiness", "read deterministic 3D readiness and geometry bindings", REVISION_INPUT_SCHEMA, True, ("geometry_not_ready",)),
        ("view.render.request", "request deterministic rendering by artifact reference", RENDER_INPUT_SCHEMA, False, ("renderer_unavailable", "renderer_contract_failed")),
        ("view.render.scene", "request a 3D_Shower scene bundle by closed scope token", SCENE_RENDER_INPUT_SCHEMA, True, ("renderer_unavailable", "renderer_contract_failed")),
        ("view.export.request", "request deterministic view export by artifact reference", EXPORT_INPUT_SCHEMA, False, ("renderer_unavailable", "renderer_contract_failed")),
    )
    return tuple(
        _spec(
            cid, purpose, schema, read_only=ro, failure_modes=failures,
            timeout_seconds=30.0 if cid == "view.render.scene" else 10.0,
        )
        for cid, purpose, schema, ro, failures in definitions
    )


class ViewCapabilityFactory:
    """Bind authoritative services once and create scope-bound executors."""

    def __init__(
        self,
        view_service: ViewService,
        *,
        renderer: DeterministicArtifactRenderer | None = None,
    ) -> None:
        self.view_service = view_service
        self.descriptors = DescriptorService(view_service)
        self.answers = GroundedAnswerService(view_service)
        self.renderer = renderer
        self._specs = {item.capability_id: item for item in view_capability_specs()}

    def specs(self) -> tuple[CapabilitySpec, ...]:
        return tuple(self._specs[key] for key in sorted(self._specs))

    def executor(self, authorized_scope: RecordScope) -> "ViewCapabilityExecutor":
        return ViewCapabilityExecutor(self, authorized_scope)

    def register_into(
        self, registry: CapabilityRegistry, authorized_scope: RecordScope
    ) -> "ViewCapabilityExecutor":
        executor = self.executor(authorized_scope)
        for spec in self.specs():
            registry.register(spec, executor.for_capability(spec.capability_id))
        return executor


class ViewCapabilityExecutor:
    def __init__(self, factory: ViewCapabilityFactory, authorized_scope: RecordScope) -> None:
        self.factory = factory
        self.view_service = factory.view_service
        self.authorized_scope = authorized_scope
        self._specs = {item.capability_id: item for item in factory.specs()}

    def for_capability(self, capability_id: str):
        if capability_id not in self._specs:
            raise KeyError(f"unknown View capability: {capability_id}")

        def execute(parameters: Mapping[str, Any], context: Any = None) -> dict[str, Any]:
            del context
            return self.execute(capability_id, parameters)

        return execute

    def execute(self, capability_id: str, parameters: Mapping[str, Any]) -> dict[str, Any]:
        spec = self._specs.get(capability_id)
        if spec is None:
            raise KeyError(f"unknown View capability: {capability_id}")
        payload = dict(parameters)
        Draft202012Validator(spec.input_schema).validate(payload)
        try:
            self._require_known_scope()
            handler = getattr(self, "_" + capability_id.replace(".", "_"))
            result = handler(payload)
            self._assert_safe(result)
            Draft202012Validator(VIEW_TOOL_OUTPUT_SCHEMA).validate(result)
            return result
        except PermissionError as error:
            return self._controlled_failure(capability_id, error)
        except LookupError as error:
            return self._controlled_failure(capability_id, error)
        except RuntimeError as error:
            return self._controlled_failure(capability_id, error)
        except ValueError as error:
            if not _is_controlled_view_error(error):
                raise
            return self._controlled_failure(capability_id, error)

    def _view_object_browse(self, parameters: Mapping[str, Any]) -> dict[str, Any]:
        objects = []
        for item in self.view_service.browse_objects():
            record = self.view_service.canonical_record(item.object_revision_ref)
            if not self._scope_matches(record.scope):
                continue
            objects.append(self._entry(
                "canonical_object", item.object_revision_ref, item.object_type,
                {"stable_key": item.stable_key, "revision": item.revision},
                "accepted", related_refs=(item.object_revision_ref,),
            ))
        refs = tuple(item["record_ref"] for item in objects)
        return self._result("view.object.browse", "accepted", False, refs, (), (), objects)

    def _view_object_card(self, parameters: Mapping[str, Any]) -> dict[str, Any]:
        obj = self._canonical(parameters)
        entries = [self._entry(
            "canonical_object", obj.object_revision_ref, obj.object_type,
            {"stable_key": obj.stable_key, "revision": obj.revision}, "accepted",
            related_refs=(*obj.geometry_binding_refs, *obj.document_binding_refs),
        )]
        entries.extend(self._property_entries(obj))
        entries.extend(self._relation_entries(obj))
        entries.extend(self._document_entries(obj))
        entries.extend(self._governance_entries(obj))
        evidence = self._validate_evidence(self._entry_evidence(entries))
        return self._result("view.object.card", "accepted", False,
                            (obj.object_revision_ref,), evidence, (), entries)

    def _view_object_properties(self, parameters: Mapping[str, Any]) -> dict[str, Any]:
        obj = self._canonical(parameters)
        entries = self._property_entries(obj)
        evidence = self._validate_evidence(self._entry_evidence(entries))
        return self._result("view.object.properties", "accepted", False,
                            (obj.object_revision_ref,), evidence, (), entries)

    def _view_object_relations(self, parameters: Mapping[str, Any]) -> dict[str, Any]:
        obj = self._canonical(parameters)
        entries = self._relation_entries(obj)
        evidence = self._validate_evidence(self._entry_evidence(entries))
        return self._result("view.object.relations", "accepted", False,
                            (obj.object_revision_ref,), evidence, (), entries)

    def _view_object_documents(self, parameters: Mapping[str, Any]) -> dict[str, Any]:
        obj = self._canonical(parameters)
        entries = self._document_entries(obj)
        evidence = self._validate_evidence(self._entry_evidence(entries))
        return self._result("view.object.documents", "accepted", False,
                            (obj.object_revision_ref,), evidence, (), entries)

    def _view_evidence_trace(self, parameters: Mapping[str, Any]) -> dict[str, Any]:
        obj = self._canonical(parameters)
        requested = str(parameters["evidence_ref"])
        closure = self._canonical_evidence_closure(obj)
        if requested not in closure:
            raise PermissionError("evidence reference is outside the canonical revision closure")
        record = self.view_service.evidence(requested)
        self._require_scope_record(record.get("scope", {}))
        entry = self._entry(
            "ground_evidence", requested, str(record.get("fact_kind") or record.get("record_type")),
            {
                "record_type": record.get("record_type"),
                "fact_kind": record.get("fact_kind"),
                "value": record.get("value", record.get("result")),
                "producer": record.get("producer"),
                "producer_version": record.get("producer_version"),
                "coordinate_system_ref": record.get("coordinate_system_ref"),
                "unit": record.get("unit"),
            },
            str(record.get("status") or "observed"), evidence_refs=(requested,),
            related_refs=(obj.object_revision_ref,),
        )
        return self._result("view.evidence.trace", "observed", False,
                            (obj.object_revision_ref,), (requested,), (), (entry,))

    def _view_governance_summary(self, parameters: Mapping[str, Any]) -> dict[str, Any]:
        obj = self._canonical(parameters)
        entries = self._governance_entries(obj)
        evidence = self._validate_evidence(self._entry_evidence(entries))
        return self._result("view.governance.summary", "accepted", False,
                            (obj.object_revision_ref,), evidence, (), entries)

    def _view_draft_preview(self, parameters: Mapping[str, Any]) -> dict[str, Any]:
        preview = self.view_service.preview(str(parameters["stable_key"]), preview=True)
        draft = self._record_by_ref(self.view_service.workspace_store, preview.draft_ref)
        self._require_scope(draft.scope)
        entries = [self._entry(
            "draft", preview.draft_ref, preview.object_type,
            {
                "stable_key": preview.stable_key,
                "provisional_revision_ref": preview.provisional_revision_ref,
                "unresolved_slots": list(preview.unresolved_slots),
            }, preview.publication_state,
            evidence_refs=tuple(
                ref for item in preview.properties for ref in item.evidence_refs
            ),
            related_refs=tuple(filter(None, (preview.provisional_revision_ref,))),
        )]
        entries.extend(self._governance_entries(preview))
        evidence = self._validate_evidence(self._entry_evidence(entries))
        revisions = tuple(filter(None, (preview.provisional_revision_ref,)))
        return self._result("view.draft.preview", preview.publication_state, True,
                            revisions, evidence, (), entries)

    def _view_answer_citations(self, parameters: Mapping[str, Any]) -> dict[str, Any]:
        obj = self._canonical(parameters)
        answer = self.factory.answers.describe_object(obj.stable_key)
        entries = tuple(self._entry(
            "answer_fact", fact.property_ref or fact.relation_revision_ref or fact.issue_ref,
            fact.predicate, fact.value, fact.state,
            evidence_refs=fact.evidence_refs,
            related_refs=tuple(filter(None, (
                fact.object_revision_ref, fact.property_ref,
                fact.relation_revision_ref, fact.issue_ref, *fact.derivation_refs,
            ))),
        ) for fact in answer.facts)
        revisions = {ref for entry in entries for ref in entry["related_refs"]
                     if ref == obj.object_revision_ref}
        if revisions != {obj.object_revision_ref}:
            raise ValueError("answer facts do not close over the requested canonical revision")
        evidence = self._validate_evidence(self._entry_evidence(entries))
        return self._result("view.answer.citations", answer.publication_state, False,
                            (obj.object_revision_ref,), evidence, (), entries)

    def _view_2d_descriptor(self, parameters: Mapping[str, Any]) -> dict[str, Any]:
        return self._geometry_descriptor("view.2d.descriptor", parameters, "2d")

    def _view_3d_readiness(self, parameters: Mapping[str, Any]) -> dict[str, Any]:
        return self._geometry_descriptor("view.3d.readiness", parameters, "3d")

    def _view_render_request(self, parameters: Mapping[str, Any]) -> dict[str, Any]:
        obj = self._canonical(parameters)
        dimension = str(parameters["dimension"])
        descriptor = self._descriptor(obj, dimension)
        if descriptor.readiness == "blocked":
            warnings = tuple(
                str(item) for item in descriptor.reason_codes if str(item).strip()
            ) or ("blocked descriptor cannot be rendered",)
            entry = self._entry(
                "artifact_request", None,
                f"{dimension}_{parameters['format']}",
                {
                    "dimension": dimension,
                    "format": parameters["format"],
                    "readiness": "blocked",
                },
                "blocked",
                related_refs=(obj.object_revision_ref, *descriptor.geometry_binding_refs),
            )
            return self._result(
                "view.render.request", "blocked", False,
                (obj.object_revision_ref,), tuple(descriptor.ground_geometry_refs),
                (), (entry,), warnings,
            )
        renderer_result = self._request_artifact(
            "render", descriptor.to_dict(), str(parameters["format"])
        )
        artifacts = self._published_artifacts(renderer_result)
        entry = self._entry(
            "artifact_request", artifacts[0] if artifacts else None,
            f"{dimension}_{parameters['format']}",
            {"dimension": dimension, "format": parameters["format"]},
            renderer_result["status"],
            related_refs=(obj.object_revision_ref, *descriptor.geometry_binding_refs),
        )
        return self._result(
            "view.render.request", renderer_result["status"], False,
            (obj.object_revision_ref,), tuple(descriptor.ground_geometry_refs),
            artifacts, (entry,), renderer_result["warnings"],
        )

    def _view_render_scene(self, parameters: Mapping[str, Any]) -> dict[str, Any]:
        renderer_result = self._request_scene_artifact(
            str(parameters["scene_scope"]), str(parameters["format"]),
        )
        artifacts = self._published_artifacts(renderer_result)
        entry = self._entry(
            "artifact_request", artifacts[0] if artifacts else None,
            f"scene_{parameters['format']}",
            {
                "scene_scope": parameters["scene_scope"],
                "format": parameters["format"],
            },
            renderer_result["status"],
        )
        return self._result(
            "view.render.scene", renderer_result["status"], False,
            (), (), artifacts, (entry,), renderer_result["warnings"],
        )

    def _view_export_request(self, parameters: Mapping[str, Any]) -> dict[str, Any]:
        obj = self._canonical(parameters)
        card = self._view_object_card({"object_revision_ref": obj.object_revision_ref})
        renderer_result = self._request_artifact(
            f"export:{parameters['export_kind']}", card["view_descriptor"],
            str(parameters["format"]),
        )
        artifacts = self._published_artifacts(renderer_result)
        entry = self._entry(
            "artifact_request", artifacts[0] if artifacts else None,
            str(parameters["export_kind"]),
            {"export_kind": parameters["export_kind"], "format": parameters["format"]},
            renderer_result["status"], related_refs=(obj.object_revision_ref,),
        )
        return self._result(
            "view.export.request", renderer_result["status"], False,
            (obj.object_revision_ref,), tuple(card["evidence_refs"]),
            artifacts, (entry,), renderer_result["warnings"],
        )

    def _canonical(self, parameters: Mapping[str, Any]):
        revision_ref = str(parameters["object_revision_ref"])
        obj = self.view_service.get_object_by_revision(revision_ref)
        self._require_scope(self.view_service.canonical_record(revision_ref).scope)
        return obj

    def _descriptor(self, obj: Any, dimension: str):
        descriptor = (
            self.factory.descriptors.describe_2d(obj.stable_key)
            if dimension == "2d" else self.factory.descriptors.describe_3d(obj.stable_key)
        )
        if descriptor.object_revision_ref != obj.object_revision_ref:
            raise ValueError("descriptor revision differs from requested canonical revision")
        self._validate_evidence(descriptor.ground_geometry_refs)
        return descriptor

    def _geometry_descriptor(
        self, capability_id: str, parameters: Mapping[str, Any], dimension: str
    ) -> dict[str, Any]:
        obj = self._canonical(parameters)
        descriptor = self._descriptor(obj, dimension)
        entry = self._entry(
            f"{dimension}_descriptor", obj.object_revision_ref, dimension,
            descriptor.to_dict(), descriptor.readiness,
            evidence_refs=descriptor.ground_geometry_refs,
            related_refs=descriptor.geometry_binding_refs,
        )
        return self._result(capability_id, descriptor.readiness, False,
                            (obj.object_revision_ref,), descriptor.ground_geometry_refs,
                            (), (entry,), descriptor.reason_codes)

    def _request_artifact(
        self, request_kind: str, descriptor: Mapping[str, Any], format: str
    ) -> dict[str, Any]:
        renderer = self.factory.renderer
        if renderer is None:
            raise RuntimeError("deterministic renderer is not configured")
        raw = dict(renderer.request(
            request_kind=request_kind, descriptor=descriptor, format=format
        ))
        if set(raw) != {"artifact_ref", "status", "warnings"}:
            raise ValueError("renderer result must contain only artifact_ref, status, warnings")
        artifact_ref = str(raw["artifact_ref"] or "")
        status = str(raw["status"])
        if status not in {
            "queued", "ready", "completed",
            "blocked", "unavailable", "renderer_unavailable", "unsupported",
        }:
            raise ValueError("renderer status must be queued, ready, completed, or controlled")
        if status in {"queued", "ready", "completed", "unsupported"}:
            if not artifact_ref.startswith("artifact:"):
                raise ValueError("renderer must return an opaque artifact: reference")
        elif artifact_ref and not artifact_ref.startswith("artifact:"):
            raise ValueError("renderer must return an opaque artifact: reference")
        if not isinstance(raw["warnings"], (list, tuple)) or not all(
            isinstance(item, str) and item for item in raw["warnings"]
        ):
            raise ValueError("renderer warnings must be strings")
        self._assert_safe(raw)
        return {
            "artifact_ref": artifact_ref,
            "status": status,
            "warnings": tuple(raw["warnings"]),
        }

    def _request_scene_artifact(self, scene_scope: str, format: str) -> dict[str, Any]:
        renderer = self.factory.renderer
        if renderer is None:
            raise RuntimeError("deterministic renderer is not configured")
        request_scene = getattr(renderer, "request_scene", None)
        if request_scene is None:
            three_d = getattr(renderer, "three_d", None)
            request_scene = getattr(three_d, "request_scene", None) if three_d is not None else None
        if request_scene is None:
            raise RuntimeError("3D scene renderer is not configured")
        raw = dict(request_scene({"scene_scope": scene_scope, "format": format}))
        if set(raw) != {"artifact_ref", "status", "warnings"}:
            raise ValueError("renderer result must contain only artifact_ref, status, warnings")
        artifact_ref = str(raw["artifact_ref"] or "")
        status = str(raw["status"])
        if status not in {
            "queued", "ready", "completed",
            "blocked", "unavailable", "renderer_unavailable", "unsupported",
        }:
            raise ValueError("renderer status must be queued, ready, completed, or controlled")
        if status in {"queued", "ready", "completed", "unsupported"}:
            if not artifact_ref.startswith("artifact:"):
                raise ValueError("renderer must return an opaque artifact: reference")
        elif artifact_ref and not artifact_ref.startswith("artifact:"):
            raise ValueError("renderer must return an opaque artifact: reference")
        if not isinstance(raw["warnings"], (list, tuple)) or not all(
            isinstance(item, str) and item for item in raw["warnings"]
        ):
            raise ValueError("renderer warnings must be strings")
        self._assert_safe(raw)
        return {
            "artifact_ref": artifact_ref,
            "status": status,
            "warnings": tuple(raw["warnings"]),
        }

    @staticmethod
    def _published_artifacts(renderer_result: Mapping[str, Any]) -> tuple[str, ...]:
        status = str(renderer_result.get("status") or "")
        artifact_ref = str(renderer_result.get("artifact_ref") or "")
        if not artifact_ref.startswith("artifact:"):
            return ()
        if status in {"blocked", "unavailable", "renderer_unavailable"}:
            return ()
        return (artifact_ref,)

    @staticmethod
    def _entry(
        entry_kind: str,
        record_ref: str | None,
        name: str | None,
        value: Any,
        state: str,
        *,
        evidence_refs: tuple[str, ...] = (),
        related_refs: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        return {
            "entry_kind": entry_kind,
            "record_ref": record_ref,
            "name": name,
            "value": value,
            "state": state,
            "evidence_refs": sorted(set(evidence_refs)),
            "related_refs": sorted(set(related_refs)),
        }

    def _property_entries(self, obj: Any) -> tuple[dict[str, Any], ...]:
        return tuple(self._entry(
            "property", item.property_ref, item.property_name, item.value,
            item.fact_state, evidence_refs=item.evidence_refs,
            related_refs=tuple(filter(None, (
                obj.object_revision_ref, item.derivation_ref, *item.validator_refs,
                *item.issue_refs,
            ))),
        ) for item in obj.properties)

    def _relation_entries(self, obj: Any) -> tuple[dict[str, Any], ...]:
        return tuple(self._entry(
            "relation", item.relation_revision_ref, item.relation_type,
            {"source_ref": item.source_ref, "target_ref": item.target_ref,
             "value_origin": item.value_origin},
            "deterministic" if item.derivation_ref else item.value_origin,
            evidence_refs=item.evidence_refs,
            related_refs=tuple(filter(None, (
                obj.object_revision_ref, item.source_ref, item.target_ref,
                item.derivation_ref,
            ))),
        ) for item in obj.relations)

    def _document_entries(self, obj: Any) -> tuple[dict[str, Any], ...]:
        return tuple(self._entry(
            "document_binding", item.document_binding_ref, item.role,
            {"document_fact_refs": list(item.document_fact_refs)}, "committed",
            evidence_refs=(*item.evidence_refs, *item.document_fact_refs),
            related_refs=(obj.object_revision_ref, *item.issue_refs),
        ) for item in obj.documents)

    def _governance_entries(self, obj: Any) -> tuple[dict[str, Any], ...]:
        records = (*obj.issues, *obj.decisions)
        return tuple(self._entry(
            item.record_type.casefold(), item.record_ref, item.reason_code,
            item.description, item.state, evidence_refs=item.evidence_refs,
        ) for item in records)

    def _canonical_evidence_closure(self, obj: Any) -> frozenset[str]:
        entries = (
            *self._property_entries(obj), *self._relation_entries(obj),
            *self._document_entries(obj), *self._governance_entries(obj),
        )
        refs = set(self._entry_evidence(entries))
        for entry in entries:
            refs.update(ref for ref in entry["related_refs"] if ref.startswith("ground:"))
        return frozenset(self._validate_evidence(tuple(refs)))

    def _validate_evidence(self, refs: tuple[str, ...] | list[str]) -> tuple[str, ...]:
        unique = tuple(sorted(set(refs)))
        if not unique:
            return ()
        if self.view_service.ground_store is None:
            raise ValueError("GroundStore is required for evidence closure")
        records = {
            str(item.to_record()["record_id"]): item
            for item in self.view_service.ground_store.iter_records()
        }
        missing = set(unique) - set(records)
        if missing:
            raise ValueError(f"evidence closure contains unknown refs: {sorted(missing)}")
        for ref in unique:
            self._require_scope(records[ref].scope)
        return unique

    @staticmethod
    def _entry_evidence(entries: Any) -> tuple[str, ...]:
        return tuple(sorted({ref for item in entries for ref in item["evidence_refs"]}))

    def _require_known_scope(self) -> None:
        stores = (
            self.view_service.ledger_store, self.view_service.ground_store,
            self.view_service.governance_store, self.view_service.workspace_store,
        )
        if not any(
            self._scope_matches(item.scope)
            for store in stores if store is not None
            for item in store.iter_records()
            if hasattr(item, "scope")
        ):
            raise PermissionError("requested scope is not present in the bound ViewService")

    def _scope_matches(self, actual: RecordScope) -> bool:
        requested = self.authorized_scope.to_record()
        observed = actual.to_record()
        return all(observed.get(key) == value for key, value in requested.items())

    def _require_scope(self, actual: RecordScope) -> None:
        if not self._scope_matches(actual):
            raise PermissionError("record is outside the authorized View scope")

    def _require_scope_record(self, value: Mapping[str, Any]) -> None:
        self._require_scope(RecordScope.from_record(value))

    @staticmethod
    def _record_by_ref(store: Any, reference: str) -> Any:
        if store is not None:
            for item in store.iter_records():
                if str(item.to_record()["record_id"]) == reference:
                    return item
        raise LookupError(f"unknown server-bound record: {reference}")

    @classmethod
    def _assert_safe(cls, value: Any, trail: tuple[str, ...] = ()) -> None:
        forbidden = {
            "bytes", "binary", "base64", "image", "image_bytes", "glb_content",
            "mesh_content", "file_path", "path", "callable", "command", "shell",
        }
        if isinstance(value, Mapping):
            for key, child in value.items():
                normalized = str(key).casefold()
                if normalized in forbidden or normalized.endswith(("_bytes", "_path")):
                    raise ValueError(f"forbidden View payload field: {'.'.join((*trail, str(key)))}")
                cls._assert_safe(child, (*trail, str(key)))
        elif isinstance(value, (list, tuple)):
            for index, child in enumerate(value):
                cls._assert_safe(child, (*trail, str(index)))
        elif isinstance(value, (bytes, bytearray, memoryview)):
            raise ValueError("binary View payloads are forbidden")
        elif isinstance(value, str) and value.strip().casefold().startswith("data:"):
            raise ValueError("inline media View payloads are forbidden")

    def _controlled_failure(self, capability_id: str, error: Exception) -> dict[str, Any]:
        text = str(error)
        folded = text.casefold()
        if "not configured" in folded or "renderer" in folded:
            reason = "renderer_unavailable"
        elif "preview" in folded:
            reason = "preview_required"
        elif "outside" in folded or "closure" in folded or "scope" in folded:
            reason = "scope_denied"
        elif "unknown" in folded:
            reason = "unknown_reference"
        elif "publication" in folded:
            reason = "answer_publication_rejected"
        else:
            reason = "invalid_input"
        return self._result(
            capability_id, "blocked", False, (), (), (),
            (self._entry(
                "error", None, reason, {"reason_code": reason}, "blocked",
            ),),
            (reason,),
        )

    @staticmethod
    def _result(
        capability_id: str,
        status: str,
        preview: bool,
        revisions: tuple[str, ...],
        evidence: tuple[str, ...] | list[str],
        artifacts: tuple[str, ...],
        entries: Any,
        warnings: tuple[str, ...] | list[str] = (),
    ) -> dict[str, Any]:
        subject_refs = tuple(sorted(set((*revisions, *artifacts))))
        return {
            "capability_id": capability_id,
            "status": status,
            "preview": preview,
            "object_revision_refs": sorted(set(revisions)),
            "evidence_refs": sorted(set(evidence)),
            "artifact_refs": sorted(set(artifacts)),
            "warnings": list(warnings),
            "view_descriptor": {
                "descriptor_kind": capability_id,
                "subject_refs": list(subject_refs),
                "entries": list(entries),
            },
        }


def _is_controlled_view_error(error: Exception) -> bool:
    text = str(error).casefold()
    tokens = (
        "preview", "renderer", "outside", "closure", "unknown",
        "scope", "publication", "descriptor revision",
        "groundstore is required",
    )
    return any(token in text for token in tokens)


def view_capability_coverage() -> dict[str, Any]:
    registered = {item.capability_id for item in view_capability_specs()}
    uncovered = tuple(
        item["component"] for item in VIEW_COMPONENT_INVENTORY
        if item["capability_id"] not in registered
    )
    return {
        "inventory_count": len(VIEW_COMPONENT_INVENTORY),
        "capability_count": len(registered),
        "uncovered_components": list(uncovered),
        "complete": not uncovered,
    }
