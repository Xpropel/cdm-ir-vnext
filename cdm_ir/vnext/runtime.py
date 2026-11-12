"""Unified vNext application runtime; all authoritative writes cross CommitEngine."""

from __future__ import annotations

import json
import logging
import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

logger = logging.getLogger(__name__)

_ASSIST_PREWARM_PID: int | None = None


def enable_assist_prewarm(on: bool = True) -> None:
    """Lets ``ProjectRuntime.prewarm_assist`` submit background assist jobs in this
    process; off by default. Only a long-lived process turns it on (the desktop bridge,
    at start): a CLI command or the import worker would end, and abandon the jobs, long
    before a request at thinking ``max`` comes back. Holds for this process, not a fork."""

    global _ASSIST_PREWARM_PID
    _ASSIST_PREWARM_PID = os.getpid() if on else None


def assist_prewarm_enabled() -> bool:
    return _ASSIST_PREWARM_PID is not None and _ASSIST_PREWARM_PID == os.getpid()


def close_assist_jobs() -> None:
    """Stops every background assist job of this process and journals it ``interrupted``,
    for a bridge shutting down; the ``atexit`` hook of the job tables does the same, but
    a SIGTERM that is not turned into ``SystemExit`` skips it."""

    from cdm_ir.llm.assist import close_all_jobs

    close_all_jobs()


_BUILDING_MODEL_IMPORT_LOCKS: dict[str, threading.Lock] = {}
_BUILDING_MODEL_IMPORT_LOCKS_GUARD = threading.Lock()


def _building_model_import_lock(root: str | Path) -> threading.Lock:
    key = str(Path(root).expanduser().resolve())
    with _BUILDING_MODEL_IMPORT_LOCKS_GUARD:
        lock = _BUILDING_MODEL_IMPORT_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _BUILDING_MODEL_IMPORT_LOCKS[key] = lock
        return lock


_GROUND_LOCKS: dict[str, Any] = {}
_GROUND_LOCKS_GUARD = threading.Lock()
# Playbooks that append to Ground and then index what they appended.
_GROUND_WRITING_PLAYBOOKS = frozenset(("intake_pipeline", "plan_intake"))


def _ground_lock(root: str | Path) -> Any:
    key = str(Path(root).expanduser().resolve())
    with _GROUND_LOCKS_GUARD:
        lock = _GROUND_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _GROUND_LOCKS[key] = lock
        return lock

from cdm_ir.capabilities import CapabilityRegistry
from cdm_ir.capabilities.models import CapabilitySpec, GroundedAction, ObjectAssemblySpec
from cdm_ir.commit import CommitEngine, CommitResult
from cdm_ir.dependency import Change, DependencyGraph, InvalidationEngine
from cdm_ir.governance import GovernanceStore, Issue
from cdm_ir.ground import DeterministicDerivation, GroundFact, GroundStore
from cdm_ir.ground.importers import LegacyGroundImporter, ParserPackGroundImporter
from cdm_ir.ground.index import GroundIndex, build_ground_index, update_ground_index
from cdm_ir.harness import ContextSnapshot, ModelConfig, RequestHeader, RunResult
from cdm_ir.kernel import CommitAuthority, RecordOrigin, RecordScope, stable_id
from cdm_ir.ledger import CanonicalObjectRevision, LedgerStore
from cdm_ir.validation import ValidationAuthority, ValidationEngine
from cdm_ir.validation.engine import ValidationContext
from cdm_ir.validation.models import ValidationReport
from cdm_ir.views import DescriptorService, GroundedAnswerService, ViewService
from cdm_ir.workspace import Claim, ObjectDraft, PropertyHypothesis, WorkspaceStore
from cdm_ir.workspace.models import RelationDraft, UnresolvedSlot


SPACE_VERSION = "1.0.0"
FORBIDDEN_PROJECT_KEYS = frozenset({"api_key", "secret", "token", "authorization"})


@dataclass(frozen=True, slots=True)
class ProjectLayout:
    root: Path

    @classmethod
    def at(cls, root: str | Path) -> "ProjectLayout":
        return cls(Path(root).expanduser().resolve())

    @property
    def manifest(self) -> Path:
        return self.root / "project.json"

    @property
    def ground(self) -> Path:
        return self.root / "ground" / "facts.jsonl"

    @property
    def ground_index(self) -> Path:
        return self.root / "ground" / "index.sqlite"

    @property
    def workspace(self) -> Path:
        return self.root / "workspace" / "records.jsonl"

    @property
    def workspace_assist(self) -> Path:
        """Assist proposals: a Workspace stream of its own, never mixed with records.jsonl."""
        return self.root / "workspace" / "assist.jsonl"

    @property
    def assist_calls(self) -> Path:
        """Assist audit log, one line per model request (no prompt text, no keys)."""
        return self.root / "assist" / "calls.jsonl"

    @property
    def assist_jobs(self) -> Path:
        """Background assist jobs, one line per state change (no prompts, no answers)."""
        return self.root / "assist" / "jobs.jsonl"

    @property
    def ledger(self) -> Path:
        return self.root / "ledger" / "records.jsonl"

    @property
    def governance(self) -> Path:
        return self.root / "governance" / "records.jsonl"

    @property
    def events(self) -> Path:
        return self.root / "sessions" / "events.jsonl"

    @property
    def reports(self) -> Path:
        return self.root / "reports"

    @property
    def artifacts(self) -> Path:
        return self.root / "artifacts"

    @property
    def views(self) -> Path:
        return self.root / "views"

    @property
    def digest(self) -> Path:
        return self.root / "views" / "project-digest.json"

    @property
    def inbox(self) -> Path:
        return self.root / "inbox"

    @property
    def inbox_manifest(self) -> Path:
        return self.root / "inbox" / "manifest.jsonl"

    @property
    def plan_intake_status(self) -> Path:
        return self.root / "inbox" / "plan-intake.jsonl"

    @property
    def review_findings(self) -> Path:
        return self.root / "review" / "findings.jsonl"

    @property
    def notes(self) -> Path:
        return self.root / "notes"

    @property
    def uploads(self) -> Path:
        return self.root / "uploads"

    @property
    def cache_llm(self) -> Path:
        return self.root / "cache" / "llm"

    @property
    def settings(self) -> Path:
        return self.root / "settings"

    @property
    def project_settings(self) -> Path:
        return self.root / "settings" / "project.json"

    @property
    def commit_authority_key(self) -> Path:
        return self.root / "trust" / "commit-authority.key"

    @property
    def validation_authority_key(self) -> Path:
        return self.root / "trust" / "validation-authority.key"

    @property
    def commits(self) -> Path:
        return self.root / "commits"

    @property
    def dependencies(self) -> Path:
        return self.root / "dependencies" / "graph.jsonl"

    def initialize(self, project_ref: str) -> dict[str, Any]:
        if (self.root / "sheet-packages").is_dir() and not self.manifest.is_file():
            raise ValueError(
                "refusing compiler outputs as a vNext project home; "
                "choose a writable root without sheet-packages/"
            )
        self.root.mkdir(parents=True, exist_ok=True)
        if self.manifest.exists():
            current = json.loads(self.manifest.read_text(encoding="utf-8"))
            if current.get("project_ref") != project_ref:
                raise ValueError("project root is already initialized for another project_ref")
            self.ensure_space()
            return self.read_manifest()
        manifest = {
            "schema_version": "1.0.0",
            "space_version": SPACE_VERSION,
            "project_ref": project_ref,
            "architecture": "ground-workspace-ledger-governance-view",
            "ledger_write_policy": "commit-engine-only",
            "legacy_write_back_allowed": False,
        }
        self.manifest.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        self.ensure_space()
        return self.read_manifest()

    def ensure_space(self) -> None:
        for path in (
            self.ground.parent,
            self.workspace.parent,
            self.ledger.parent,
            self.governance.parent,
            self.events.parent,
            self.reports,
            self.artifacts,
            self.views,
            self.inbox / "dwg",
            self.inbox / "references",
            self.review_findings.parent,
            self.notes,
            self.uploads,
            self.cache_llm,
            self.settings,
            self.commits,
            self.dependencies.parent,
            self.commit_authority_key.parent,
        ):
            path.mkdir(parents=True, exist_ok=True)
        if self.manifest.is_file():
            self._upgrade_manifest()

    def read_manifest(self) -> dict[str, Any]:
        if not self.manifest.is_file():
            raise FileNotFoundError(f"vNext project is not initialized: {self.manifest}")
        payload = json.loads(self.manifest.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("project.json must be an object")
        leaked = sorted(key for key in payload if str(key).casefold() in FORBIDDEN_PROJECT_KEYS)
        if leaked:
            self._record_credential_warning(leaked)
            payload = {
                key: value for key, value in payload.items()
                if str(key).casefold() not in FORBIDDEN_PROJECT_KEYS
            }
        return payload

    def project_ref(self) -> str:
        return str(self.read_manifest()["project_ref"])

    def _upgrade_manifest(self) -> None:
        raw = json.loads(self.manifest.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return
        leaked = [key for key in list(raw) if str(key).casefold() in FORBIDDEN_PROJECT_KEYS]
        changed = False
        if leaked:
            self._record_credential_warning(leaked)
            for key in leaked:
                raw.pop(key, None)
            changed = True
        if not raw.get("space_version"):
            raw["space_version"] = SPACE_VERSION
            changed = True
        if changed:
            self.manifest.write_text(
                json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )

    def _record_credential_warning(self, keys: Iterable[str]) -> None:
        path = self.reports / "security-warnings.json"
        self.reports.mkdir(parents=True, exist_ok=True)
        rows: list[Any] = []
        if path.is_file():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, list):
                    rows = loaded
            except json.JSONDecodeError:
                rows = []
        rows.append({
            "code": "credentials_in_project_json",
            "keys": [str(item) for item in keys],
        })
        path.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


@dataclass(frozen=True, slots=True)
class AssemblyExecution:
    assembly: ObjectAssemblySpec
    action: GroundedAction
    capability: CapabilitySpec
    draft: ObjectDraft
    hypotheses: tuple[PropertyHypothesis, ...]
    validation: ValidationReport
    commit: CommitResult


@dataclass(frozen=True, slots=True)
class PreparedAssembly:
    assembly: ObjectAssemblySpec
    action: GroundedAction
    capability: CapabilitySpec
    draft: ObjectDraft
    hypotheses: tuple[PropertyHypothesis, ...]
    claims: tuple[Claim, ...]
    relation_drafts: tuple[RelationDraft, ...]
    ground_records: tuple[GroundFact | DeterministicDerivation, ...]
    validation: ValidationReport


@dataclass(frozen=True, slots=True)
class _ToolRegistry:
    """A built ``tools/invoke`` registry and what it was built from (``ProjectRuntime.tool_registry``)."""

    display_port: Any
    intake_port: Any
    stamps: tuple[Any, ...]
    registry: CapabilityRegistry


def _file_stamp(path: Path) -> tuple[int, int, int] | None:
    try:
        status = path.stat()
    except OSError:
        return None
    return (status.st_size, status.st_mtime_ns, status.st_ino)


class ProjectRuntime:
    """One application composition root shared by CLI, Harness, slices, and Views."""

    def __init__(self, layout: ProjectLayout) -> None:
        self.layout = layout
        self.project_ref = layout.project_ref()
        self.ground = GroundStore(layout.ground)
        self.workspace = WorkspaceStore(layout.workspace)
        self.commit_authority = CommitAuthority.load_or_create(
            layout.commit_authority_key
        )
        validation_authority = ValidationAuthority.load_or_create(
            layout.validation_authority_key
        )
        if validation_authority.authority_id == self.commit_authority.authority_id:
            raise PermissionError("validation and commit authorities must be isolated")
        self.validation_verifier = validation_authority.verifier()
        self.ledger = LedgerStore(
            layout.ledger,
            trusted_authority=self.commit_authority,
            bundle_root=layout.commits,
        )
        self.governance = GovernanceStore(
            layout.governance,
            trusted_authority=self.commit_authority,
            bundle_root=layout.commits,
        )
        self.validation = ValidationEngine(
            self.governance, authority=validation_authority
        )
        # One signed pass over the commit bundles serves both the dependency
        # rebuild and the first Ledger read; a second full pass at first view
        # access doubled cold-open time on real projects.
        self.dependencies = DependencyGraph(
            layout.dependencies,
            authoritative_bundles=self.ledger.iter_bundles_priming_records(),
        )
        self.commit = CommitEngine(
            self.ledger, self.governance, authority=self.commit_authority,
            validation_verifier=self.validation_verifier,
            dependency_graph=self.dependencies,
        )
        self.views = ViewService(
            self.ledger, ground_store=self.ground, governance_store=self.governance,
            workspace_store=self.workspace,
        )
        self.answers = GroundedAnswerService(self.views)
        self.descriptors = DescriptorService(self.views)
        self._intake_port: Any | None = None
        self._assist: Any | None = None
        self._assist_lock = threading.Lock()
        self._tool_registry: _ToolRegistry | None = None
        self._tool_registry_lock = threading.Lock()

    def invalidate(self, changes: Iterable[Change]) -> dict[str, Any]:
        result = InvalidationEngine(self.dependencies).invalidate(tuple(changes))
        return {
            "changed_refs": list(result.changed_refs),
            "stale_draft_refs": list(result.stale_draft_refs),
            "stale_revision_refs": list(result.stale_revision_refs),
            "stale_view_refs": list(result.stale_view_refs),
            "stale_cache_refs": list(result.stale_cache_refs),
            "graph": self.dependencies.snapshot(),
        }

    def dependency_consumers(self, source_ref: str) -> dict[str, Any]:
        consumers = self.dependencies.consumers(source_ref)
        return {
            "source_ref": source_ref,
            "consumer_refs": list(consumers),
            "consumer_count": len(consumers),
            "graph": self.dependencies.snapshot(),
        }

    @classmethod
    def initialize(cls, root: str | Path, project_ref: str) -> "ProjectRuntime":
        layout = ProjectLayout.at(root)
        layout.initialize(project_ref)
        return cls(layout)

    @classmethod
    def open(cls, root: str | Path) -> "ProjectRuntime":
        layout = ProjectLayout.at(root)
        if not layout.manifest.is_file():
            raise FileNotFoundError(f"vNext project is not initialized: {layout.manifest}")
        layout.ensure_space()
        return cls(layout)

    def ground_lock(self) -> Any:
        """Per-project lock over Ground imports, intake playbooks and index builds.

        Shared by every ProjectRuntime opened on this root in the process: the
        desktop bridge reopens runtimes (and imports or indexes) while a
        background plan intake on the previous instance may still be writing.
        """
        return _ground_lock(self.layout.root)

    def import_ground(self, source: str | Path) -> dict[str, Any]:
        with self.ground_lock():
            return self._import_ground(source)

    def _import_ground(self, source: str | Path) -> dict[str, Any]:
        source_path = Path(source).expanduser().resolve()
        manifest_path = source_path / "manifest.json"
        if manifest_path.is_file():
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        else:
            manifest = {}
        report_path = self.layout.reports / "ground-import.json"
        if isinstance(manifest.get("files"), dict):
            report = ParserPackGroundImporter(source_path, self.project_ref).import_to(
                self.layout.ground, report_path=report_path
            )
        else:
            report = LegacyGroundImporter(source_path, self.project_ref).import_to(
                self.layout.ground, report_path=report_path
            )
        payload = report.to_record()
        if (source_path / "sheet-packages").is_dir() and not isinstance(manifest.get("files"), dict):
            self.set_compiler_outputs_ref(source_path)
            intake = self.run_intake()
            payload["intake"] = {
                "session_id": intake.session_id,
                "playbook_id": intake.playbook_id,
                "stop_reason": intake.stop_reason.value,
            }
        return payload

    def import_building_model(
        self, source: str | Path, *, revise_existing: bool = False
    ) -> dict[str, Any]:
        from .building_model_import import import_building_model

        report = import_building_model(self, source, revise_existing=revise_existing)
        return report.as_dict()

    def _read_building_model_stamp_from_disk(self) -> tuple[str, str]:
        """Always re-read project.json from disk. No in-memory stamp cache."""
        if not self.layout.manifest.is_file():
            return "", ""
        payload = json.loads(self.layout.manifest.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            return "", ""
        return (
            str(payload.get("building_model_import_signature") or ""),
            str(payload.get("building_model_quality_stamp") or ""),
        )

    def _building_model_import_is_current(self, signature: str, quality_stamp: str) -> bool:
        disk_signature, disk_quality = self._read_building_model_stamp_from_disk()
        return disk_signature == signature and disk_quality == quality_stamp

    def building_model_import_pending(self, source: str | Path | None = None) -> bool:
        """Cheap staleness probe: two file stats plus one manifest read.

        True means ``maybe_import_building_model`` would actually run (source
        signature or quality stamp is stale). Never imports anything itself.
        """
        from .building_model_import import QUALITY_STAMP, source_signature

        resolved = self._resolve_building_model_source(source)
        if resolved is None:
            return False
        if not (resolved / "building-model" / "building_objects.jsonl").is_file():
            return False
        return not self._building_model_import_is_current(
            source_signature(resolved), QUALITY_STAMP
        )

    def maybe_import_building_model(self, source: str | Path | None = None) -> dict[str, Any]:
        """Idempotent pipeline hook. Never raises; failures become Issues."""
        from .building_model_import import QUALITY_STAMP, import_building_model, source_signature

        resolved = self._resolve_building_model_source(source)
        if resolved is None:
            return {"status": "skipped", "reason": "no_compiler_outputs"}
        signature = source_signature(resolved)
        objects_path = resolved / "building-model" / "building_objects.jsonl"
        if not objects_path.is_file():
            with _building_model_import_lock(self.layout.root):
                disk_signature, _disk_quality = self._read_building_model_stamp_from_disk()
                if disk_signature != signature:
                    self._patch_manifest(building_model_import_signature=signature)
            return {
                "status": "skipped",
                "reason": "no_building_model",
                "source": str(resolved),
            }
        lock = _building_model_import_lock(self.layout.root)
        with lock:
            if self._building_model_import_is_current(signature, QUALITY_STAMP):
                return {
                    "status": "skipped",
                    "reason": "unchanged",
                    "source": str(resolved),
                    "signature": signature,
                }
            _disk_signature, quality = self._read_building_model_stamp_from_disk()
            try:
                report = import_building_model(
                    self, resolved, revise_existing=quality != QUALITY_STAMP
                )
            except Exception as exc:  # noqa: BLE001 — pipeline must not stall on import
                self._record_building_model_import_issue(
                    reason_code="import_failed",
                    description=f"building-model auto-import failed: {exc}",
                )
                payload = {
                    "status": "error",
                    "error": str(exc),
                    "source": str(resolved),
                }
                self._write_building_model_import_report(payload)
                return payload
            if self._building_model_import_is_current(signature, QUALITY_STAMP):
                return {
                    "status": "skipped",
                    "reason": "unchanged",
                    "source": str(resolved),
                    "signature": signature,
                }
            payload = report.as_dict()
            payload["status"] = "ran"
            payload["signature"] = signature
            self._write_building_model_import_report(payload)
            self._patch_manifest(
                building_model_import_signature=signature,
                building_model_quality_stamp=QUALITY_STAMP,
                building_model_import_summary={
                    "total": report.total,
                    "accepted": report.accepted,
                    "rejected": report.rejected,
                    "skipped": report.skipped,
                },
            )
            if report.rejected:
                self._record_building_model_import_issue(
                    reason_code="import_rejected",
                    description=(
                        f"building-model import rejected {report.rejected}/"
                        f"{report.total} objects from {resolved}"
                    ),
                )
            return payload

    def index_ground(self) -> dict[str, Any]:
        with self.ground_lock():
            return build_ground_index(self.layout.ground, self.layout.ground_index)

    def refresh_ground_index(self) -> dict[str, Any]:
        """Index facts appended since the last build; full rebuild only when required."""
        with self.ground_lock():
            return update_ground_index(self.layout.ground, self.layout.ground_index)

    def _has_plan_doc(self) -> bool:
        try:
            return any(
                getattr(item, "fact_kind", None) == "plan_doc"
                for item in self.ground.iter_records()
            )
        except Exception:
            return False

    def plan_entries_needing_reparse(self) -> list[str]:
        """Inbox entries whose latest plan intake predates the current plan parser."""

        from cdm_ir.capabilities.plan_tools import _fact_payload
        from cdm_ir.plan.chapter_tree import PLAN_PARSE_VERSION

        latest: dict[str, Any] = {}
        for item in self.ground.iter_records():
            if getattr(item, "fact_kind", None) != "plan_doc":
                continue
            current = latest.get(item.stable_key)
            if current is None or item.revision > current.revision:
                latest[item.stable_key] = item
        entries: list[str] = []
        for fact in latest.values():
            payload = _fact_payload(fact)
            entry_id = str(payload.get("inbox_entry_id") or "")
            if entry_id and payload.get("parse_version") != PLAN_PARSE_VERSION:
                entries.append(entry_id)
        return entries

    def ground_index(self) -> GroundIndex:
        if not self.layout.ground_index.is_file():
            raise FileNotFoundError("Ground index is absent; run the index command first")
        return GroundIndex(self.layout.ground_index)

    def execute_assembly(
        self,
        *,
        stable_key: str,
        scope: RecordScope,
        origin: RecordOrigin,
        capability: CapabilitySpec,
        action: GroundedAction,
        assembly: ObjectAssemblySpec,
        ground_records: Iterable[GroundFact | DeterministicDerivation],
        unresolved_slot_refs: tuple[str, ...] = (),
        record_events: bool = True,
    ) -> AssemblyExecution:
        if origin in {RecordOrigin.PARSER, RecordOrigin.DETERMINISTIC}:
            raise ValueError("execute_assembly rejects Ground-class origins")
        prepared = self.prepare_assembly(
            stable_key=stable_key, scope=scope, origin=origin,
            capability=capability, action=action, assembly=assembly,
            ground_records=ground_records, unresolved_slot_refs=unresolved_slot_refs,
        )
        committed = self.commit_prepared(prepared)
        if record_events:
            self._record_direct_execution(prepared, committed)
        return AssemblyExecution(
            prepared.assembly, prepared.action, prepared.capability, prepared.draft,
            prepared.hypotheses, prepared.validation, committed,
        )

    def prepare_assembly(
        self,
        *,
        stable_key: str,
        scope: RecordScope,
        origin: RecordOrigin,
        capability: CapabilitySpec,
        action: GroundedAction,
        assembly: ObjectAssemblySpec,
        ground_records: Iterable[GroundFact | DeterministicDerivation],
        unresolved_slot_refs: tuple[str, ...] = (),
    ) -> PreparedAssembly:
        assembly = self._canonical_assembly(assembly)
        records = tuple(ground_records)
        hypotheses = self._append_hypotheses(stable_key, scope, origin, assembly)
        claims = self._append_claims(stable_key, scope, origin, assembly)
        relations = self._append_relations(stable_key, scope, origin, assembly)
        slot_refs = unresolved_slot_refs or self._append_slots(stable_key, scope, origin, assembly)
        latest = self._latest_draft(stable_key)
        draft = ObjectDraft(
            stable_key=stable_key,
            revision=1 if latest is None else latest.revision + 1,
            supersedes_refs=() if latest is None else (self._ref(latest),),
            scope=scope,
            proposed_object_type=assembly.object_type,
            property_hypothesis_refs=tuple(self._ref(item) for item in hypotheses),
            evidence_refs=self._assembly_evidence_refs(assembly),
            origin=origin,
            geometry_fact_refs=assembly.geometry_fact_refs,
            document_fact_refs=assembly.document_fact_refs,
            relation_draft_refs=tuple(self._ref(item) for item in relations),
            unresolved_slot_refs=slot_refs,
            assembly_rationale=assembly.assembly_rationale,
        )
        self.workspace.append(draft)
        validation = self.validation.validate(ValidationContext(
            action=action, capability=capability, assembly=assembly, draft=draft,
            property_hypotheses=hypotheses, ground_records=records,
            relation_drafts=relations, claims=claims,
            ledger_records=tuple(
                item for item in self.ledger.iter_records()
                if isinstance(item, CanonicalObjectRevision)
            ),
        ))
        return PreparedAssembly(
            assembly, action, capability, draft, hypotheses, claims, relations, records,
            validation,
        )

    def commit_prepared(self, prepared: PreparedAssembly) -> CommitResult:
        return self.commit.commit_object(
            action=prepared.action, capability=prepared.capability,
            assembly=prepared.assembly, draft=prepared.draft,
            property_hypotheses=prepared.hypotheses,
            ground_facts=prepared.ground_records, validation=prepared.validation,
            relation_drafts=prepared.relation_drafts,
            claims=prepared.claims,
        )

    def _record_direct_execution(
        self, prepared: PreparedAssembly, committed: CommitResult
    ) -> None:
        from cdm_ir.harness import EventType, SessionEventStore

        store = SessionEventStore(self.layout.events)
        session_id = prepared.action.action_id
        common = {"session_id": session_id, "turn_id": "direct", "step_id": "assembly"}
        store.append(
            **common, event_type=EventType.REQUEST_HEADER,
            payload={"request_header": {
                "request_id": prepared.action.action_id,
                "session_id": session_id,
                "goal": prepared.action.goal,
                "scope": prepared.action.scope.to_record(),
                "skill_ids": [prepared.action.skill_ref],
                "allowed_object_types": list(prepared.action.allowed_object_types),
                "caller_ref": prepared.draft.origin.value,
            }},
        )
        store.append(
            **common, event_type=EventType.DRAFT_CREATED,
            payload={"assembly_spec": prepared.assembly.to_dict(),
                     "draft_ref": self._ref(prepared.draft)},
        )
        store.append(
            **common, event_type=EventType.VALIDATION,
            payload={"validation": prepared.validation.to_dict()},
        )
        store.append(
            **common, event_type=EventType.DECISION,
            payload={"decision_ref": committed.decision_ref, "outcome": committed.outcome,
                     "issue_refs": list(committed.issue_refs)},
        )
        if committed.canonical_ref:
            store.append(
                **common, event_type=EventType.COMMIT,
                payload={"canonical_ref": committed.canonical_ref},
            )
        store.append(
            **common, event_type=EventType.ANSWER,
            payload={"outcome": committed.outcome,
                     "canonical_ref": committed.canonical_ref},
        )

    def run_supervisor(
        self,
        header: RequestHeader,
        *,
        provider: Any,
        model_config: ModelConfig,
        context_snapshot: ContextSnapshot | None = None,
    ) -> RunResult:
        from cdm_ir.harness import ContextCompiler, ModelGateway, SessionEventStore, SkillRegistry, SupervisorAgent
        from .ports import CapabilityToolPort, IndexedFactQueryPort, ValidationCommitPort

        registry = self.capability_registry()
        bridge = ValidationCommitPort(self, header, model_config=model_config)
        index = (
            self.ground_index() if self.layout.ground_index.is_file() else None
        )
        agent = SupervisorAgent(
            event_store=SessionEventStore(self.layout.events),
            skill_registry=SkillRegistry.builtin(),
            context_compiler=ContextCompiler(IndexedFactQueryPort(self.ground_index())),
            model_gateway=ModelGateway(provider),
            tool_runtime=CapabilityToolPort(
                registry,
                store=self.ground,
                index=index,
                workspace_store=self.workspace,
            ),
            model_config=model_config,
            validation_port=bridge,
            commit_port=bridge,
        )
        return agent.run(header, context_snapshot=context_snapshot)

    def run_playbook(
        self,
        header: RequestHeader,
        playbook_id: str,
        *,
        search_text: str | None = None,
    ) -> Any:
        if playbook_id not in _GROUND_WRITING_PLAYBOOKS:
            return self._run_playbook(header, playbook_id, search_text=search_text)
        with self.ground_lock():
            return self._run_playbook(header, playbook_id, search_text=search_text)

    def _run_playbook(
        self,
        header: RequestHeader,
        playbook_id: str,
        *,
        search_text: str | None = None,
    ) -> Any:
        from cdm_ir.deterministic import DeterministicRunner
        from cdm_ir.deterministic.bridge import DeterministicCommitBridge
        from cdm_ir.harness.events import SessionEventStore
        from cdm_ir.harness.skills import SkillRegistry
        from .ports import CapabilityToolPort

        registry = self.capability_registry()
        index = (
            self.ground_index() if self.layout.ground_index.is_file() else None
        )
        from cdm_ir.harness.contracts import StopReason
        runner = DeterministicRunner(
            event_store=SessionEventStore(self.layout.events),
            skill_registry=SkillRegistry.builtin(),
            tool_port=CapabilityToolPort(
                registry,
                store=self.ground,
                index=index,
                workspace_store=self.workspace,
            ),
            commit_bridge=DeterministicCommitBridge(self),
        )
        result = runner.run(header, playbook_id, search_text=search_text)
        if playbook_id == "intake_pipeline" and result.stop_reason is StopReason.COMPLETED:
            self.rebuild_digest()
            self._write_intake_audit(result)
            self._patch_manifest(
                intake_session_ref=result.session_id,
                intake_catalog_hash=self._compiler_catalog_hash(),
            )
            if self.layout.ground.is_file():
                self.refresh_ground_index()
            self.prewarm_assist()
        if playbook_id == "plan_intake" and (
            result.stop_reason is StopReason.COMPLETED or self._has_plan_doc()
        ):
            if self.layout.ground.is_file():
                self.refresh_ground_index()
            self.rebuild_digest()
            self.prewarm_plan_images([search_text] if search_text else None)
        return result

    def capability_registry(
        self,
        display_port: Any | None = None,
        intake_port: Any | None = None,
    ) -> CapabilityRegistry:
        from cdm_ir.scene3d.service import RuntimeSceneService

        from .ports import build_capability_registry
        from .render2d import Shower2DRenderer
        from .render3d import CompositeViewRenderer, Shower3DRenderer

        compiler_ref = self._manifest_get("compiler_outputs_ref")
        runtime_scene = RuntimeSceneService(
            project_ref=self.project_ref,
            outputs_root=compiler_ref,
            overlay_factory=lambda: self.assist_services().overlay(index=None),
        ) if compiler_ref else None
        return build_capability_registry(
            (
                GroundIndex(self.layout.ground_index)
                if self.layout.ground_index.is_file() else None
            ),
            validation_engine=self.validation,
            view_service=self.views,
            view_scope=RecordScope(project_ref=self.project_ref),
            view_renderer=CompositeViewRenderer(
                Shower2DRenderer(self.layout, view_service=self.views),
                Shower3DRenderer(
                    self.layout,
                    view_service=self.views,
                    outputs_root=compiler_ref,
                    runtime_scene=runtime_scene,
                ),
            ),
            display_port=display_port,
            intake_port=intake_port if intake_port is not None else self.intake_port(),
            workspace_store=self.workspace,
            plan_inbox=self.plan_inbox(),
            compiler_outputs_dir=compiler_ref,
            findings_store=self.findings_store(),
            assist=self.assist_services(),
        )

    def tool_registry(self, display_port: Any | None = None) -> CapabilityRegistry:
        """The registry ``tools/invoke`` runs, rebuilt only when what it was built from changed.

        A build checks every capability schema: one to several seconds under load, which every
        tool call used to pay against host timeouts as short as 5 s. Executors read Ground, the
        plan inbox, findings, settings and compiler outputs when they run; a build binds only the
        display and intake ports, the Ground index or its absence, and the compiler outputs ref.
        The key is those plus the stamps of the files everything else is read from, so the call
        after a Ground write, an intake, an upload or a settings change gets a fresh registry.
        One build at a time; callers that waited for it take it.
        """

        with self._tool_registry_lock:
            intake_port = self.intake_port()
            stamps = self._tool_registry_stamps()
            cached = self._tool_registry
            if (
                cached is not None
                and cached.display_port is display_port
                and cached.intake_port is self._intake_port
                and cached.stamps == stamps
            ):
                return cached.registry
            registry = self.capability_registry(display_port=display_port, intake_port=intake_port)
            self._tool_registry = _ToolRegistry(display_port, self._intake_port, stamps, registry)
            return registry

    def _tool_registry_stamps(self) -> tuple[Any, ...]:
        compiler_ref = str(self._manifest_get("compiler_outputs_ref") or "")
        paths = [
            self.layout.manifest,
            self.layout.project_settings,
            self.layout.ground_index,
            self.layout.inbox_manifest,
            self.layout.plan_intake_status,
        ]
        if compiler_ref:
            paths.append(Path(compiler_ref))
        return (compiler_ref, *(_file_stamp(path) for path in paths))

    def assist_services(self) -> Any:
        """The project's ``AssistServices``: one per runtime, since registries are rebuilt (each
        ``capability_registry`` call, ``tool_registry`` when its inputs change) and the session
        quotas, provider and task registry must outlive them."""

        with self._assist_lock:
            if self._assist is None:
                from cdm_ir.capabilities.assist_support import AssistServices

                self._assist = AssistServices.for_layout(self.layout, project_ref=self.project_ref)
            return self._assist

    def prewarm_assist(self) -> Any:
        """Background assist jobs for every enabled project and drawing task still to ask;
        the prewarm thread or None. Nothing unless ``enable_assist_prewarm`` turned it on in
        this process, or while assist is off. Never raises: called when the runtime gets its
        compiler outputs and after an intake completes."""

        if not assist_prewarm_enabled():
            return None
        try:
            thread = self.assist_services().prewarm()
        except Exception:  # noqa: BLE001 - prewarming never fails startup or intake
            logger.warning("assist prewarm failed for %s", self.project_ref, exc_info=True)
            thread = None
        self.prewarm_plan_images()
        return thread

    def prewarm_plan_images(self, entry_ids: Iterable[str] | None = None) -> Any:
        """Background transcription jobs for the plans' pictures still to read (every plan, or
        ``entry_ids``); the prewarm thread or None. Gated as ``prewarm_assist``; the task's own
        switch, off by default, decides the rest. Never raises: called by ``prewarm_assist``
        and after a plan intake."""

        if not assist_prewarm_enabled():
            return None
        try:
            from cdm_ir.capabilities.plan_image_tools import prewarm_plan_images

            return prewarm_plan_images(self.assist_services(), self.plan_inbox(), entry_ids=entry_ids)
        except Exception:  # noqa: BLE001 - prewarming never fails startup or intake
            logger.warning("plan image prewarm failed for %s", self.project_ref, exc_info=True)
            return None

    def close(self, timeout: float | None = None) -> None:
        """Stops this runtime's background assist jobs. The job table is shared by the
        runtimes of one project in the process and stops with the last of them."""

        with self._assist_lock:
            assist = self._assist
        if assist is not None:
            if timeout is None:
                assist.close()
            else:
                assist.close(timeout)

    def intake_port(self) -> Any:
        if self._intake_port is not None:
            return self._intake_port
        ref = self._manifest_get("compiler_outputs_ref")
        if ref:
            root = Path(ref)
            if root.is_dir():
                from cdm_ir.capabilities.intake_tools import CompilerIntakeCatalogPort
                self._intake_port = CompilerIntakeCatalogPort(root)
                return self._intake_port
        from cdm_ir.capabilities.intake_tools import NullIntakeCatalogPort
        return NullIntakeCatalogPort()

    def set_compiler_outputs_ref(
        self, path: str | Path | None, *, auto_import: bool = True
    ) -> None:
        """Point the runtime at compiler outputs and (by default) auto-import.

        ``auto_import=False`` only defers the building-model import; callers
        that pass it own the follow-up ``maybe_import_building_model()`` call
        (the desktop bridge runs it on a background thread so POST /sessions
        is not blocked for minutes by a quality-stamp re-import).
        """
        if path is None:
            from cdm_ir.capabilities.intake_tools import NullIntakeCatalogPort
            self._intake_port = NullIntakeCatalogPort()
            self._patch_manifest(compiler_outputs_ref=None)
            return
        raw = Path(path)
        if not raw.is_absolute() and ".." in raw.parts:
            raise ValueError("compiler outputs path must not escape via relative segments")
        resolved = raw.expanduser().resolve()
        if not resolved.is_dir():
            raise ValueError(f"compiler outputs are not a directory: {resolved}")
        from cdm_ir.capabilities.intake_tools import CompilerIntakeCatalogPort
        self._intake_port = CompilerIntakeCatalogPort(resolved)
        self._patch_manifest(compiler_outputs_ref=str(resolved))
        self.prewarm_assist()
        if auto_import:
            self.maybe_import_building_model(resolved)

    def run_intake(self, *, session_id: str | None = None) -> Any:
        from datetime import datetime, timezone

        from cdm_ir.harness import RequestHeader

        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        session_id = session_id or f"deterministic:intake_pipeline:{stamp}"
        header = RequestHeader(
            request_id=f"request:{session_id}",
            session_id=session_id,
            goal="Run deterministic playbook intake_pipeline",
            scope=RecordScope(project_ref=self.project_ref),
            skill_ids=("constitution.grounded", "task.deterministic_intake"),
            allowed_object_types=(),
            caller_ref="deterministic_runner",
        )
        result = self.run_playbook(header, "intake_pipeline")
        self.maybe_import_building_model()
        return result

    def plan_inbox(self) -> Any:
        from cdm_ir.capabilities.plan_tools import LayoutPlanInbox

        return LayoutPlanInbox(self.layout)

    def findings_store(self) -> Any:
        from cdm_ir.review.findings_store import ReviewFindingsStore

        return ReviewFindingsStore(self.layout.review_findings, project_ref=self.project_ref)

    def run_plan_intake(
        self,
        *,
        session_id: str | None = None,
        inbox_entry_id: str | None = None,
    ) -> Any:
        from datetime import datetime, timezone

        from cdm_ir.harness import RequestHeader

        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        session_id = session_id or f"deterministic:plan_intake:{stamp}"
        header = RequestHeader(
            request_id=f"request:{session_id}",
            session_id=session_id,
            goal="Run deterministic playbook plan_intake",
            scope=RecordScope(project_ref=self.project_ref),
            skill_ids=("constitution.grounded", "task.deterministic_plan_intake"),
            allowed_object_types=(),
            caller_ref="deterministic_runner",
        )
        return self.run_playbook(header, "plan_intake", search_text=inbox_entry_id or "")

    def rebuild_digest(self) -> dict[str, Any]:
        from .digest import build_project_digest

        payload = build_project_digest(self.ground, self.project_ref)
        dest = self.layout.digest
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".tmp")
        tmp.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        tmp.replace(dest)
        return payload

    def digest_is_stale(self) -> bool:
        from .digest import digest_source_hash

        if not self.layout.digest.is_file():
            return True
        payload = json.loads(self.layout.digest.read_text(encoding="utf-8"))
        return str(payload.get("source_revision_hash") or "") != digest_source_hash(self.ground)

    def _compiler_catalog_hash(self) -> str:
        hasher = getattr(self.intake_port(), "catalog_revision_hash", None)
        return str(hasher()) if callable(hasher) else ""

    def intake_is_stale(self) -> bool:
        """True when intake should run again before the project is served.

        The digest only tracks Ground, so a project whose compiler outputs were
        rebuilt — or whose intake predates a fix to what intake writes — looks
        fresh forever and never picks the new facts up. Recording the catalog
        revision intake actually consumed closes that: a project with no
        recorded hash re-runs once.
        """

        if self.digest_is_stale():
            return True
        current = self._compiler_catalog_hash()
        if not current:
            return False
        return str(self._manifest_get("intake_catalog_hash") or "") != current

    def load_digest(self) -> dict[str, Any] | None:
        if not self.layout.digest.is_file():
            return None
        payload = json.loads(self.layout.digest.read_text(encoding="utf-8"))
        return payload if isinstance(payload, dict) else None

    def digest_summary(self, *, max_sheets: int = 12) -> dict[str, Any]:
        from .digest import summarize_digest

        if self.digest_is_stale():
            payload = self.rebuild_digest()
        else:
            payload = self.load_digest() or self.rebuild_digest()
        return summarize_digest(payload, max_sheets=max_sheets)

    def _resolve_building_model_source(self, source: str | Path | None) -> Path | None:
        if source is not None:
            path = Path(source).expanduser().resolve()
            return path if path.is_dir() else None
        ref = self._manifest_get("compiler_outputs_ref")
        if not ref:
            return None
        path = Path(str(ref)).expanduser()
        if not path.is_absolute():
            path = path.resolve()
        return path if path.is_dir() else None

    def _write_building_model_import_report(self, payload: dict[str, Any]) -> None:
        path = self.layout.reports / "building-model-import.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    def _record_building_model_import_issue(
        self, *, reason_code: str, description: str
    ) -> None:
        issue = Issue(
            stable_key=stable_id(
                "issue", "building-model-import", self.project_ref, reason_code, description
            ),
            scope=RecordScope(project_ref=self.project_ref),
            issue_kind="building_model_import_failed",
            subject_refs=(self.project_ref,),
            reason_code=reason_code,
            description=description[:2000],
            origin=RecordOrigin.CODE,
        )
        try:
            self.governance.append(issue)
        except Exception:
            self._write_building_model_import_report({
                "status": "error",
                "issue_write_failed": True,
                "reason_code": reason_code,
                "description": description,
            })

    def _manifest_data(self) -> dict[str, Any]:
        if not self.layout.manifest.is_file():
            return {}
        try:
            return self.layout.read_manifest()
        except FileNotFoundError:
            return {}

    def _manifest_get(self, key: str) -> Any:
        return self._manifest_data().get(key)

    def _patch_manifest(self, **fields: Any) -> None:
        current = self._manifest_data()
        current.update(fields)
        for key in list(current):
            if str(key).casefold() in FORBIDDEN_PROJECT_KEYS:
                current.pop(key, None)
        self.layout.manifest.write_text(
            json.dumps(current, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    def _write_intake_audit(self, result: Any) -> None:
        from datetime import datetime, timezone

        emitted = 0
        for citation in getattr(result, "citations", ()) or ():
            if citation:
                emitted += 1
        report = {
            "session_id": result.session_id,
            "playbook_id": result.playbook_id,
            "stop_reason": result.stop_reason.value,
            "emitted_count": emitted,
            "generated_at": datetime.now(timezone.utc).isoformat(),
        }
        path = self.layout.reports / "intake-run.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def _append_hypotheses(
        self, stable_key: str, scope: RecordScope, origin: RecordOrigin,
        assembly: ObjectAssemblySpec,
    ) -> tuple[PropertyHypothesis, ...]:
        result = []
        for index, assertion in enumerate(assembly.properties):
            key = stable_id("hypothesis", stable_key, assertion.property_name, index)
            latest = self._latest_workspace(key, PropertyHypothesis)
            item = PropertyHypothesis(
                stable_key=key, revision=1 if latest is None else latest.revision + 1,
                supersedes_refs=() if latest is None else (self._ref(latest),),
                scope=scope, subject_ref=stable_key,
                property_name=assertion.property_name, value=assertion.value,
                value_state=assertion.value_state, evidence_refs=assertion.evidence_refs,
                derivation_ref=assertion.derivation_ref, alternatives=assertion.alternatives,
                origin=origin,
            )
            self.workspace.append(item)
            result.append(item)
        return tuple(result)

    def _append_claims(
        self, stable_key: str, scope: RecordScope, origin: RecordOrigin,
        assembly: ObjectAssemblySpec,
    ) -> tuple[Claim, ...]:
        result = []
        for index, assertion in enumerate(assembly.properties):
            key = stable_id("claim", stable_key, assertion.property_name, index)
            latest = self._latest_workspace(key, Claim)
            basis = (
                "deterministic_derivation" if assertion.derivation_ref
                else "normalized_evidence" if assertion.value_state == "normalized"
                else "verbatim_evidence"
            )
            item = Claim(
                stable_key=key, revision=1 if latest is None else latest.revision + 1,
                supersedes_refs=() if latest is None else (self._ref(latest),),
                scope=scope, subject_ref=stable_key,
                predicate=assertion.property_name, value=assertion.value,
                basis=basis, evidence_refs=assertion.evidence_refs,
                derivation_ref=assertion.derivation_ref, origin=origin,
            )
            self.workspace.append(item)
            result.append(item)
        return tuple(result)

    def _append_slots(
        self, stable_key: str, scope: RecordScope, origin: RecordOrigin,
        assembly: ObjectAssemblySpec,
    ) -> tuple[str, ...]:
        refs = []
        for index, raw in enumerate(assembly.unresolved_slots):
            key = stable_id("unresolved-slot", stable_key, raw["slot_name"], index)
            latest = self._latest_workspace(key, UnresolvedSlot)
            item = UnresolvedSlot(
                stable_key=key, revision=1 if latest is None else latest.revision + 1,
                supersedes_refs=() if latest is None else (self._ref(latest),),
                scope=scope, subject_ref=stable_key, slot_name=str(raw["slot_name"]),
                reason_code=str(raw["reason_code"]),
                evidence_refs=tuple(raw["evidence_refs"]), origin=origin,
                required_for_commit=bool(raw["required_for_commit"]),
            )
            self.workspace.append(item)
            refs.append(self._ref(item))
        return tuple(refs)

    def _append_relations(
        self, stable_key: str, scope: RecordScope, origin: RecordOrigin,
        assembly: ObjectAssemblySpec,
    ) -> tuple[RelationDraft, ...]:
        relations = []
        for index, raw in enumerate(assembly.relation_candidates):
            key = stable_id("relation-draft", stable_key, raw["relation_type"], index)
            latest = self._latest_workspace(key, RelationDraft)
            item = RelationDraft(
                stable_key=key, revision=1 if latest is None else latest.revision + 1,
                supersedes_refs=() if latest is None else (self._ref(latest),),
                scope=scope, relation_type=str(raw["relation_type"]),
                source_ref=str(raw["source_ref"]), target_ref=str(raw["target_ref"]),
                evidence_refs=tuple(raw["evidence_refs"]), origin=origin,
                rationale=str(raw["rationale"]),
                source_role=str(raw["source_role"]),
                target_role=str(raw["target_role"]),
                derivation_ref=raw.get("derivation_ref"),
                document_fact_refs=tuple(raw["document_fact_refs"]),
            )
            self.workspace.append(item)
            relations.append(item)
        return tuple(relations)

    def _latest_draft(self, stable_key: str) -> ObjectDraft | None:
        return self._latest_workspace(stable_key, ObjectDraft)

    @staticmethod
    def _canonical_assembly(assembly: ObjectAssemblySpec) -> ObjectAssemblySpec:
        payload = assembly.to_dict()
        for relation in payload["relation_candidates"]:
            relation["evidence_refs"] = sorted(set(relation["evidence_refs"]))
            relation["document_fact_refs"] = sorted(
                set(relation["document_fact_refs"])
            )
        for slot in payload["unresolved_slots"]:
            slot["evidence_refs"] = sorted(set(slot["evidence_refs"]))
        return ObjectAssemblySpec.from_dict(payload)

    @staticmethod
    def _assembly_evidence_refs(assembly: ObjectAssemblySpec) -> tuple[str, ...]:
        refs = set(assembly.geometry_fact_refs) | set(assembly.document_fact_refs)
        for assertion in assembly.properties:
            refs.update(assertion.evidence_refs)
            if assertion.derivation_ref:
                refs.add(assertion.derivation_ref)
        for relation in assembly.relation_candidates:
            refs.update(relation["evidence_refs"])
            refs.update(relation["document_fact_refs"])
            if relation.get("derivation_ref"):
                refs.add(str(relation["derivation_ref"]))
        for slot in assembly.unresolved_slots:
            refs.update(slot["evidence_refs"])
        return tuple(sorted(refs))

    def _latest_workspace(self, stable_key: str, kind: type[Any]) -> Any | None:
        matches = [
            item for item in self.workspace.iter_records()
            if isinstance(item, kind) and item.stable_key == stable_key
        ]
        return max(matches, key=lambda item: item.revision) if matches else None

    @staticmethod
    def _ref(value: Any) -> str:
        return str(value.to_record()["record_id"])


__all__ = [
    "AssemblyExecution",
    "PreparedAssembly",
    "ProjectLayout",
    "ProjectRuntime",
    "assist_prewarm_enabled",
    "close_assist_jobs",
    "enable_assist_prewarm",
]
