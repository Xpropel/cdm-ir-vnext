"""Assist services of one project for the capability layer (docs/llm-assisted-tools-architecture.md
§3.8, §3.11, §3.14, §6.3).

``AssistServices`` is the only holder of a model provider on the capability side:
``assist.resolve`` (``assist_tools.py``) gets it, deterministic tools get an
``AssistOverlay`` (``assist_overlay.py``) built on ``AssistReads``, the part of the
services that holds no provider, runner or quota, and reads the proposal stream through
a ``ProposalReader`` (no writer: the ``ProposalBook`` stays on the services). Switches are read on every call;
the provider, the task registry and the session quotas live as long as the project
runtime.

Task registration
-----------------
Every module named ``assist_tasks.py`` under ``cdm_ir/`` that defines
``register(registry)`` is loaded on first use, in module-name order; adding a task
module edits no shared file. ``register`` calls ``AssistRegistry.register(task, …)``
with, per task:

- ``scope="drawing"`` or ``"project"``: the task runs on ``assist.resolve {task,
  drawing_id?}``. ``builder(build)`` receives an ``AssistBuild`` for one drawing (or
  for the project) and returns its candidates, or None when there is nothing to ask.
- ``routes=(extractor_id, …)``: the task resolves Ground candidates of those
  extractors on ``assist.resolve {fact_refs}``; ``builder(build)`` receives the
  routed Ground records in ``build.records``.

Builders are pure: they read ``build.entities`` (the compiler sheets) and
``build.ground`` (Ground lookups) and write nothing. The overlay rebuilds a facts
proposal's case from its subject record alone, so a record must give the same case
(same evidence refs and texts) whichever records it was built with, or its proposals
read as stale. A module that fails to import or register is skipped and named in
``task_errors``; the others still load.

Proposal stream
---------------
``workspace/assist.jsonl`` (§3.8), a ``WorkspaceStore`` of its own. One record per
case fingerprint and kind, ``origin=llm``, ``status=proposed``:

- ``PropertyHypothesis`` at ``assist:<task>:<fingerprint>:value``: a closed-choice
  decision that recovered a value (``value={"text": …, "option_id", "label", …}``,
  ``value_state="proposed"``).
- ``Claim`` at ``assist:<task>:<fingerprint>``: a closed-choice decision without a
  value (``basis="closed_option"``) or a schema task's verified content
  (``basis="verified_content"``), ``predicate="assist.<task>"``.

The store fixes one record type per stable key, hence the ``:value`` suffix: a case
answered once with and once without a value keeps both keys, and the record
appended last is the live answer. Every value carries ``items`` (each verified
item: subject, payload, evidence, checks, flags, ``dedup_key``) and ``assist``
(task, prompt and rules version, fingerprint, scope, model). An answer equal to the
live one appends nothing; a changed one appends the next revision. Items without a
fingerprint are keyed on the digest of the candidates they came from
(``candidates_basis``). An item whose subject is not on its task's side (§4.1:
``plan.*`` tasks about ``plan:`` / ``plan-image:``, all others about drawing refs) is
refused before a record is built.
"""

from __future__ import annotations

import importlib
import json
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import Any

import cdm_ir
from cdm_ir.kernel.contracts import RecordOrigin, RecordScope, canonical_hash, deserialize_record
from cdm_ir.llm.assist import (
    SESSION_MAX_WAIT_S,
    AssistAuditLog,
    AssistCallContext,
    AssistConfig,
    AssistJobs,
    AssistOutcome,
    AssistProposal,
    AssistRegistry,
    AssistRunner,
    LLMProviderAdapter,
    RegisteredTask,
    SessionQuota,
    SessionQuotaBook,
    is_offline_provider,
    open_jobs,
    release_jobs,
    resolve_assist_config,
)
from cdm_ir.llm.assist.contract import is_real_ref, plain
from cdm_ir.llm.assist.jobs import CLOSE_JOIN_S, DEFAULT_JOB_WORKERS
from cdm_ir.workspace import Claim, PropertyHypothesis, WorkspaceStore


TASK_MODULE_FILENAME = "assist_tasks.py"
VALUE_KEY_SUFFIX = ":value"
PROVENANCE = "llm_assisted"
SCOPE_KINDS = ("facts", "project", "drawing")
DEMAND_POLL_S = 2.0  # how often the demand thread looks whether its services closed
_CALL_LOCAL_KEYS = frozenset({"case_id", "item_id"})
_MEMO_SIZE = 64


# --------------------------------------------------------------------------- task modules


def discover_task_modules(root: str | Path | None = None, package: str = "cdm_ir") -> tuple[str, ...]:
    """Dotted names of the ``assist_tasks.py`` modules under ``root`` (default: the cdm_ir package)."""

    base = Path(root) if root is not None else Path(cdm_ir.__file__).resolve().parent
    names = []
    for path in base.rglob(TASK_MODULE_FILENAME):
        parts = path.relative_to(base).with_suffix("").parts
        if any(part.startswith((".", "_")) or part == "tests" for part in parts[:-1]):
            continue
        names.append(".".join((package, *parts)))
    return tuple(sorted(names))


def load_task_registry(modules: Iterable[str]) -> tuple[AssistRegistry, tuple[str, ...]]:
    """A registry with the tasks of ``modules`` and the errors of those that failed."""

    registry = AssistRegistry()
    errors: list[str] = []
    for name in modules:
        try:
            module = importlib.import_module(name)
            register = getattr(module, "register", None)
            if not callable(register):
                errors.append(f"{name}: no register(registry)")
                continue
            register(registry)
        except Exception as error:  # noqa: BLE001 - one broken task module must not take the others down
            errors.append(f"{name}: {type(error).__name__}: {error}"[:300])
    return registry, tuple(errors)


# --------------------------------------------------------------------------- builder inputs


class GroundView:
    """Ground lookups for task builders: ``get`` and ``get_many``, nothing that writes."""

    def __init__(self, index: Any = None) -> None:
        self._index = index

    def get(self, ref: str) -> Mapping[str, Any] | None:
        if self._index is None or not isinstance(ref, str) or not ref:
            return None
        record = self._index.get(ref)
        return record if isinstance(record, Mapping) else None

    def get_many(self, refs: Iterable[str]) -> dict[str, Mapping[str, Any]]:
        found: dict[str, Mapping[str, Any]] = {}
        for ref in refs:
            record = self.get(ref)
            if record is not None:
                found[ref] = record
        return found

    def is_latest(self, record: Mapping[str, Any]) -> bool:
        """False when the index knows a newer revision of ``record``."""

        latest_of = getattr(self._index, "latest_record_ids", None)
        key = record.get("stable_key")
        if not callable(latest_of) or not isinstance(key, str) or not key:
            return True
        try:
            latest = latest_of([key]).get(key)
        except Exception:  # noqa: BLE001 - an index without revisions: take the record as it is
            return True
        return latest is None or latest == record.get("record_id")


@dataclass(frozen=True, slots=True)
class AssistBuild:
    """What a task's ``builder`` receives (see the module docstring)."""

    task_id: str
    scope: str  # SCOPE_KINDS
    project_ref: str
    drawing_id: str | None = None
    records: tuple[Mapping[str, Any], ...] = ()  # facts: the Ground records routed to the task
    entities: Any = None  # SheetEntityPort of the compiler outputs, or None
    ground: GroundView | None = None

    @property
    def fact_refs(self) -> tuple[str, ...]:
        return tuple(str(record.get("record_id") or "") for record in self.records)


def extractor_id_of(record: Mapping[str, Any]) -> str | None:
    """The extractor that produced a Ground candidate (``value.candidate.extractor_id`` and kin)."""

    containers: list[Mapping[str, Any]] = []
    value = record.get("value")
    if isinstance(value, Mapping):
        containers.extend(
            nested for nested in (value.get(key) for key in ("candidate", "coverage", "payload"))
            if isinstance(nested, Mapping)
        )
        containers.append(value)
    containers.append(record)
    for container in containers:
        found = container.get("extractor_id")
        if isinstance(found, str) and found.strip():
            return found.strip()
    return None


def candidates_basis(task: Any, candidates: Any) -> str:
    """Digest of what the model is shown for ``candidates``, with the fingerprints of the items
    they ask for when the task names them: the key of items without a fingerprint, and what
    tells a background job ran on these candidates (``AssistBackground.status``). An item's
    fingerprint may cover inputs the model is not shown (what its answer is checked against),
    so the same view with other fingerprints is other candidates: their stored proposals are
    no longer the overlay's, and the job is not taken for their answer."""

    render = getattr(task, "render_candidates", None)
    view = render(candidates) if callable(render) else getattr(candidates, "view", candidates)
    allowed = getattr(task, "allowed_refs", None)
    refs = sorted(allowed(candidates)) if callable(allowed) else plain(getattr(candidates, "refs", None))
    material = {
        "task": getattr(task, "task_id", None),
        "prompt_version": getattr(task, "prompt_version", None),
        "rules_version": getattr(task, "rules_version", None),
        "view": plain(view),
        "refs": refs,
    }
    items = sorted(expected_fingerprints(task, candidates))
    if items:
        material["items"] = items
    text = json.dumps(material, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=repr)
    return "basis:" + canonical_hash(text)[:32]


def expected_fingerprints(task: Any, candidates: Any) -> frozenset[str]:
    """Fingerprints of the items ``candidates`` ask for (the task's ``expected_items``)."""

    hook = getattr(task, "expected_items", None)
    items = hook(candidates) if callable(hook) else ()
    return frozenset(
        item.fingerprint for item in items or ()
        if isinstance(getattr(item, "fingerprint", None), str) and item.fingerprint
    )


def evidence_texts(candidates: Any) -> dict[str, str]:
    """Real ref → original text of the evidence in closed-choice cases ({} for other candidates)."""

    texts: dict[str, str] = {}
    if isinstance(candidates, (str, bytes, Mapping)) or not isinstance(candidates, Sequence):
        return texts
    for case in candidates:
        for item in getattr(case, "evidence", ()) or ():
            ref, text = getattr(item, "ref", None), getattr(item, "text", None)
            if isinstance(ref, str) and isinstance(text, str):
                texts.setdefault(ref, text)
    return texts


# --------------------------------------------------------------------------- proposal stream


@dataclass(frozen=True, slots=True)
class StoredProposal:
    """One proposal record of ``workspace/assist.jsonl`` as read back."""

    record_id: str
    record_type: str  # Claim | PropertyHypothesis
    task_id: str
    prompt_version: str
    rules_version: str | None
    fingerprint: str
    subject_ref: str
    items: tuple[Mapping[str, Any], ...]
    evidence_refs: tuple[str, ...]
    scope: Mapping[str, Any]
    model: str | None
    derivation_ref: str | None
    content: str
    written: bool = False  # appended by this write; False: the live record already said the same

    @property
    def drawing_id(self) -> str | None:
        value = self.scope.get("drawing_id")
        return value if isinstance(value, str) and value else None


def _field(record: Any, name: str) -> Any:
    return record.get(name) if isinstance(record, Mapping) else getattr(record, name, None)


def stored_proposal(record: Any, *, written: bool = False) -> StoredProposal | None:
    """``record`` (a Workspace model or its dict) as a proposal, or None when it is not one."""

    value = _field(record, "value")
    if not isinstance(value, Mapping):
        return None
    meta, items = value.get("assist"), value.get("items")
    if not isinstance(meta, Mapping) or not isinstance(items, (list, tuple)):
        return None
    task_id, fingerprint = meta.get("task_id"), meta.get("fingerprint")
    if not isinstance(task_id, str) or not isinstance(fingerprint, str):
        return None
    record_type = _field(record, "record_type") or type(record).__name__
    return StoredProposal(
        record_id=str(_field(record, "record_id") or ""),
        record_type=str(record_type),
        task_id=task_id,
        prompt_version=str(meta.get("prompt_version") or ""),
        rules_version=meta.get("rules_version"),
        fingerprint=fingerprint,
        subject_ref=str(_field(record, "subject_ref") or ""),
        items=tuple(item for item in items if isinstance(item, Mapping)),
        evidence_refs=tuple(_field(record, "evidence_refs") or ()),
        scope=dict(meta.get("scope") or {}),
        model=meta.get("model"),
        derivation_ref=_field(record, "derivation_ref"),
        content=str(meta.get("content") or ""),
        written=written,
    )


@dataclass(frozen=True, slots=True)
class ProposalGroup:
    """The accepted items of one run that share a fingerprint and a record type: one record."""

    task_id: str
    prompt_version: str
    rules_version: str | None
    model: str | None
    fingerprint: str
    keyed_on: str  # fingerprint | candidates
    record_type: str
    subject_ref: str
    proposals: tuple[AssistProposal, ...]
    scope: Mapping[str, Any]
    record_scope: RecordScope

    @property
    def stable_key(self) -> str:
        key = f"assist:{self.task_id}:{self.fingerprint}"
        return key + VALUE_KEY_SUFFIX if self.record_type == "PropertyHypothesis" else key

    def items(self) -> list[dict[str, Any]]:
        return [
            {
                "subject_ref": proposal.subject_ref or self.subject_ref,
                "payload": plain({
                    key: value for key, value in proposal.payload.items() if key not in _CALL_LOCAL_KEYS
                }),
                "evidence_refs": list(proposal.evidence_refs),
                "checks": list(proposal.checks),
                "flags": list(proposal.flags),
                "dedup_key": proposal.dedup_key,
            }
            for proposal in self.proposals
        ]

    def content(self) -> str:
        return canonical_hash({
            "record_type": self.record_type,
            "subject_ref": self.subject_ref,
            "task_id": self.task_id,
            "prompt_version": self.prompt_version,
            "rules_version": self.rules_version,
            "scope": plain(self.scope),
            "items": self.items(),
        })

    def evidence_refs(self) -> tuple[str, ...]:
        """The cited evidence; a decision that cites none rests on its subject."""

        refs = {ref for proposal in self.proposals for ref in proposal.evidence_refs}
        return tuple(sorted(refs or {self.subject_ref}))

    def build(self, revision: int, supersedes: tuple[str, ...]) -> Claim | PropertyHypothesis:
        first = self.proposals[0].payload
        meta = {
            "task_id": self.task_id,
            "prompt_version": self.prompt_version,
            "rules_version": self.rules_version,
            "fingerprint": self.fingerprint,
            "keyed_on": self.keyed_on,
            "model": self.model,
            "scope": plain(self.scope),
            "proposal_ids": [proposal.record_id for proposal in self.proposals],
            "content": self.content(),
        }
        value: dict[str, Any] = {"items": self.items(), "assist": meta}
        if isinstance(first.get("option_id"), str):
            value["option_id"] = first["option_id"]
            value["label"] = first.get("label")
        common = {
            "stable_key": self.stable_key,
            "scope": self.record_scope,
            "subject_ref": self.subject_ref,
            "evidence_refs": self.evidence_refs(),
            "origin": RecordOrigin.LLM,
            "derivation_ref": next((p.call_ref for p in self.proposals if p.call_ref), None),
            "validator_refs": tuple(sorted({ref for p in self.proposals for ref in p.validator_refs})),
            "revision": revision,
            "supersedes_refs": supersedes,
        }
        if self.record_type == "PropertyHypothesis":
            value["text"] = first.get("value_text")
            prop = first.get("property")
            return PropertyHypothesis(
                property_name=prop if isinstance(prop, str) and prop else self.task_id,
                value=value,
                value_state="proposed",
                **common,
            )
        return Claim(
            predicate=f"assist.{self.task_id}",
            value=value,
            basis="closed_option" if "option_id" in value else "verified_content",
            **common,
        )


def subject_on_its_side(task_id: str, subject_ref: Any) -> bool:
    """§4.1: a plan task (``plan.*``) proposes about ``plan:`` / ``plan-image:`` subjects only,
    every other task about drawing subjects (``ground:``, a Ground record id, ``cad:``) only."""

    if not is_real_ref(subject_ref):
        return False
    sides = ("plan:", "plan-image:") if task_id.startswith("plan.") else ("ground:", "ground.", "cad:")
    return subject_ref.startswith(sides)


def proposal_groups(
    outcome: AssistOutcome,
    *,
    basis: str,
    scope: Mapping[str, Any],
    record_scope: RecordScope,
) -> tuple[tuple[ProposalGroup, ...], int]:
    """The records a usable outcome's accepted items become, and how many items were refused
    because their subject is not on the task's side. Unverifiable items are never stored."""

    if not outcome.usable:
        return (), 0
    grouped: OrderedDict[tuple[str, str], list[AssistProposal]] = OrderedDict()
    refused = 0
    for proposal in outcome.proposals():
        if not subject_on_its_side(outcome.task_id, proposal.subject_ref):
            refused += 1
            continue
        payload = proposal.payload
        valued = isinstance(payload.get("option_id"), str) and isinstance(payload.get("value_text"), str)
        kind = "PropertyHypothesis" if valued else "Claim"
        grouped.setdefault((proposal.fingerprint or basis, kind), []).append(proposal)
    groups = []
    for (fingerprint, kind), members in grouped.items():
        group = ProposalGroup(
            task_id=outcome.task_id,
            prompt_version=outcome.prompt_version,
            rules_version=outcome.meta.get("rules_version"),
            model=outcome.meta.get("model"),
            fingerprint=fingerprint,
            keyed_on="candidates" if fingerprint == basis else "fingerprint",
            record_type=kind,
            subject_ref=str(members[0].subject_ref),
            proposals=tuple(members),
            scope=dict(scope),
            record_scope=record_scope,
        )
        groups.append(group)
    return tuple(groups), refused


class _BookIndex:
    __slots__ = ("latest", "live")

    def __init__(self) -> None:
        self.latest: dict[str, tuple[int, str]] = {}  # stable_key → (revision, record_id)
        self.live: dict[tuple[str, str], StoredProposal] = {}  # (task, fingerprint) → last appended

    def add(self, record: Any) -> StoredProposal | None:
        stored = stored_proposal(record)
        if stored is None:
            return None
        key, revision = str(_field(record, "stable_key")), int(_field(record, "revision") or 0)
        if revision > self.latest.get(key, (0, ""))[0]:
            self.latest[key] = (revision, stored.record_id)
        self.live[(stored.task_id, stored.fingerprint)] = stored
        return stored


class ProposalReader:
    """``workspace/assist.jsonl``, read only: what the overlay holds. It reads the file
    itself and holds no store, so nothing reachable from it can append."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).expanduser().resolve()
        self._cached: tuple[Any, _BookIndex] | None = None

    def version(self) -> tuple[int, int] | None:
        """(st_mtime_ns, st_size) of the stream, None without one (as ``WorkspaceStore``)."""

        try:
            stat = self.path.stat()
        except OSError:
            return None
        return (stat.st_mtime_ns, stat.st_size)

    def _index(self) -> _BookIndex:
        version = self.version()
        cached = self._cached
        if version is not None and cached is not None and cached[0] == version:
            return cached[1]
        index = _BookIndex()
        try:
            with self.path.open(encoding="utf-8") as stream:
                lines = [line for line in stream if line.strip()]
        except FileNotFoundError:
            lines = []
        for line in lines:
            index.add(deserialize_record(json.loads(line)))
        if version is not None and self.version() == version:  # not across an append
            self._cached = (version, index)
        return index

    def live(self, task_id: str) -> tuple[StoredProposal, ...]:
        """The live record of every fingerprint of ``task_id``, in append order."""

        return tuple(
            stored for (task, _), stored in self._index().live.items() if task == task_id
        )


class ProposalBook(ProposalReader):
    """``workspace/assist.jsonl`` as ``assist.resolve`` and its jobs write it (``AssistServices`` only)."""

    def __init__(self, path: str | Path) -> None:
        super().__init__(path)
        self.store = WorkspaceStore(path)
        self._lock = threading.Lock()

    def write(self, groups: Sequence[ProposalGroup]) -> tuple[StoredProposal, ...]:
        """Append what changed; return the live record of every group, in group order."""

        if not groups:
            return ()
        with self._lock:
            for attempt in range(3):
                index = self._index()
                try:
                    written = tuple(self._write(index, group) for group in groups)
                except ValueError:
                    # Another writer moved a key between the read and the append: re-read.
                    self._cached = None
                    if attempt == 2:
                        raise
                    continue
                self._cached = None
                return written
        raise AssertionError("unreachable")

    def _write(self, index: _BookIndex, group: ProposalGroup) -> StoredProposal:
        content = group.content()
        live = index.live.get((group.task_id, group.fingerprint))
        if live is not None and live.record_type == group.record_type and live.content == content:
            return replace(live, written=False)
        latest = index.latest.get(group.stable_key)
        revision = 1 if latest is None else latest[0] + 1
        supersedes = () if latest is None else (latest[1],)
        record = self.store.append(group.build(revision, supersedes))
        stored = index.add(record)
        assert stored is not None
        return replace(stored, written=True)


# --------------------------------------------------------------------------- services


def _compiler_outputs_of(layout: Any) -> Any:
    """``compiler_outputs_ref`` of the project manifest, read on every call (None without one)."""

    try:
        return layout.read_manifest().get("compiler_outputs_ref")
    except (FileNotFoundError, ValueError):
        return None


class AssistReads:
    """Everything reading proposals needs and nothing that reaches a model or writes: the
    switches, the task registry, the proposal stream (``ProposalReader``), the builder
    inputs and the memoised builders. ``AssistOverlay`` holds only this.

    ``entities`` and ``index`` may be the object itself, a path, or a zero-argument
    callable returning either (the project runtime passes callables, so a changed
    compiler outputs ref or a rebuilt index is picked up). ``registry`` is for tests
    and harnesses; without it the registry is loaded from the ``assist_tasks.py``
    modules (or ``task_modules``).
    """

    def __init__(
        self,
        *,
        project_ref: str,
        proposals_path: str | Path,
        project_settings_path: str | Path | None = None,
        entities: Any = None,
        index: Any = None,
        environ: Mapping[str, str] | None = None,
        registry: AssistRegistry | None = None,
        task_modules: Iterable[str] | None = None,
    ) -> None:
        self.project_ref = str(project_ref)
        self.proposals = ProposalReader(proposals_path)
        self.project_settings_path = (
            Path(project_settings_path) if project_settings_path is not None else None
        )
        self._environ = environ
        self._entities = entities
        self._index = index
        self._registry = registry
        self._task_modules = tuple(task_modules) if task_modules is not None else None
        self._task_errors: tuple[str, ...] = ()
        self._lock = threading.RLock()
        self._ports: dict[str, Any] = {}
        self._indexes: dict[str, Any] = {}
        self._memo: OrderedDict[Any, Any] = OrderedDict()

    def config(self) -> AssistConfig:
        return resolve_assist_config(self._environ, project_settings_path=self.project_settings_path)

    def registry(self) -> AssistRegistry:
        with self._lock:
            if self._registry is None:
                modules = self._task_modules if self._task_modules is not None else discover_task_modules()
                self._registry, self._task_errors = load_task_registry(modules)
            return self._registry

    @property
    def task_errors(self) -> tuple[str, ...]:
        self.registry()
        return self._task_errors

    def entities(self) -> Any | None:
        """The compiler sheets (``SheetEntityPort``), or None when there are none."""

        source = self._entities
        if callable(source) and not hasattr(source, "drawing_ids"):
            source = source()
        if source is None or hasattr(source, "drawing_ids"):
            return source
        root = Path(source)
        with self._lock:
            port = self._ports.get(str(root))
            if port is None:
                from .sheet_entities import CompilerSheetEntityPort

                port = self._ports[str(root)] = CompilerSheetEntityPort(root)
        return port if getattr(port, "available", True) else None

    def ground_index(self) -> Any | None:
        source = self._index
        if callable(source) and not hasattr(source, "get"):
            source = source()
        if source is None or hasattr(source, "get"):
            return source
        path = Path(source)
        if not path.is_file():
            return None
        with self._lock:
            index = self._indexes.get(str(path))
            if index is None:
                from cdm_ir.ground.index import GroundIndex

                index = self._indexes[str(path)] = GroundIndex(path)
        return index

    def build(self, entry: RegisteredTask, build: AssistBuild) -> Any:
        """``entry.builder(build)``, memoised while the sheets (or the Ground records) are unchanged."""

        if entry.builder is None:
            raise LookupError(f"assist task {entry.task_id!r} has no builder")
        key = self._memo_key(entry, build)
        if key is not None:
            with self._lock:
                if key in self._memo:
                    self._memo.move_to_end(key)
                    return self._memo[key]
        candidates = entry.builder(build)
        if key is not None:
            with self._lock:
                self._memo[key] = candidates
                while len(self._memo) > _MEMO_SIZE:
                    self._memo.popitem(last=False)
        return candidates

    @staticmethod
    def _memo_key(entry: RegisteredTask, build: AssistBuild) -> Any:
        base = (entry.task_id, entry.prompt_version, entry.builder, build.scope, build.drawing_id)
        if build.scope == "facts":
            refs = build.fact_refs
            return (*base, refs) if refs and all(refs) else None
        entities = build.entities
        token_of = getattr(entities, "cache_token", None)
        if not callable(token_of):
            return None
        drawings = (build.drawing_id,) if build.scope == "drawing" else tuple(entities.drawing_ids())
        tokens = tuple(token_of(drawing) for drawing in drawings)
        if any(token is None for token in tokens):
            return None
        try:
            hash(tokens)
        except TypeError:
            return None
        return (*base, tokens)


class AssistServices:
    """Assist state of one project (see the module docstring): ``reads`` plus the
    provider, the shared runner, the background jobs and the session quotas. Only
    ``assist.resolve`` and the prewarm get this; deterministic tools get ``overlay()``.

    Takes the ``AssistReads`` arguments and ``audit_path``, ``cache_dir``, ``jobs_path``
    (the jobs journal; one table per journal in the process), ``clock``, ``wall_clock``,
    ``max_sessions`` and, for tests and harnesses, ``provider`` (without it DeepSeek with
    the project's text model), ``background=False`` (no jobs: ``assist.resolve`` runs what
    fits its own window), ``job_workers`` and ``wait_cap_s`` (caps a tool call's wait).
    """

    def __init__(
        self,
        *,
        project_ref: str,
        proposals_path: str | Path,
        audit_path: str | Path | None = None,
        cache_dir: str | Path | None = None,
        jobs_path: str | Path | None = None,
        project_settings_path: str | Path | None = None,
        entities: Any = None,
        index: Any = None,
        environ: Mapping[str, str] | None = None,
        provider: Any = None,
        registry: AssistRegistry | None = None,
        task_modules: Iterable[str] | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
        max_sessions: int = 256,
        background: bool = True,
        job_workers: int = DEFAULT_JOB_WORKERS,
        wait_cap_s: float | None = None,
    ) -> None:
        self.reads = AssistReads(
            project_ref=project_ref,
            proposals_path=proposals_path,
            project_settings_path=project_settings_path,
            entities=entities,
            index=index,
            environ=environ,
            registry=registry,
            task_modules=task_modules,
        )
        self._book = ProposalBook(proposals_path)
        self.audit_path = Path(audit_path) if audit_path is not None else None
        self.cache_dir = Path(cache_dir) if cache_dir is not None else None
        self.jobs_path = Path(jobs_path) if jobs_path is not None else None
        self.clock = clock
        self.wall_clock = wall_clock
        self.wait_cap_s = wait_cap_s
        self._provider = provider
        self._quotas = SessionQuotaBook(self._new_quota, max_sessions=max_sessions)
        self._waits = SessionQuotaBook(self._new_wait_quota, max_sessions=max_sessions)
        self._lock = threading.RLock()
        self._providers: dict[str, Any] = {}
        self._runners: dict[str, AssistRunner] = {}
        self._cache: Any = None
        self._audit: AssistAuditLog | None = None
        self._background_on = bool(background)
        self._job_workers = job_workers
        self._jobs: AssistJobs | None = None
        self._background: Any = None
        self._demands: Any = None
        self._closed = False
        self.provider_error: str | None = None

    @classmethod
    def for_layout(cls, layout: Any, *, project_ref: str | None = None, **kwargs: Any) -> "AssistServices":
        """Services at the project's own locations (``ProjectLayout``).

        The sheets come from the manifest through the layout alone: a source that holds the
        project runtime would hand the overlay a path to these services and their provider."""

        kwargs.setdefault("index", layout.ground_index)
        kwargs.setdefault("entities", partial(_compiler_outputs_of, layout))
        return cls(
            project_ref=project_ref or layout.project_ref(),
            proposals_path=layout.workspace_assist,
            audit_path=layout.assist_calls,
            cache_dir=layout.cache_llm,
            jobs_path=layout.assist_jobs,
            project_settings_path=layout.project_settings,
            **kwargs,
        )

    # -- the read side --------------------------------------------------------

    @property
    def project_ref(self) -> str:
        return self.reads.project_ref

    @property
    def proposals(self) -> ProposalBook:
        """The proposal stream with its writer (the overlay reads it through ``reads``)."""

        return self._book

    @property
    def task_errors(self) -> tuple[str, ...]:
        return self.reads.task_errors

    def config(self) -> AssistConfig:
        return self.reads.config()

    def registry(self) -> AssistRegistry:
        return self.reads.registry()

    def entities(self) -> Any | None:
        return self.reads.entities()

    def ground_index(self) -> Any | None:
        return self.reads.ground_index()

    def build(self, entry: RegisteredTask, build: AssistBuild) -> Any:
        return self.reads.build(entry, build)

    def overlay(self, *, index: Any = None) -> Any:
        """The read-only overlay deterministic tools get (``assist_overlay.AssistOverlay``);
        it sees the states of the background jobs through ``JobStates``, never the table."""

        from .assist_background import JobStates
        from .assist_overlay import AssistOverlay

        journal = self.jobs_path if self._background_on else None
        return AssistOverlay(self.reads, index=index, jobs=JobStates(journal, self._job_options()), demands=self.demands())

    def demands(self) -> Any:
        """The queue of drawings deterministic tools asked to be read (``AssistDemands``),
        served by a daemon thread of these services that submits them (``AssistBackground.demand``);
        None without a background or once closed."""

        if not self._background_on or self._closed:
            return None
        with self._lock:
            if self._closed:
                return None
            if self._demands is None:
                from .assist_overlay import AssistDemands

                self._demands = AssistDemands()
                threading.Thread(target=self._serve_demands, args=(self._demands,), name="assist-demands", daemon=True).start()
            return self._demands

    def _serve_demands(self, demands: Any) -> None:
        while not self._closed:
            key = demands.take(DEMAND_POLL_S)
            if key is None:
                continue
            try:
                answer = self.background.demand(*key)
            except Exception as error:  # noqa: BLE001 - a demand that cannot be met is reported, never raised
                from cdm_ir.vnext.credentials import redact

                answer = {"state": "not_run", "reason": redact(f"{type(error).__name__}: {error}")[:200]}
            demands.settle(key, answer)

    # -- the model side -------------------------------------------------------

    @property
    def offline(self) -> bool:
        """An injected replay or scripted provider (``CDM_IR_REAL_LLM_DISABLED`` does not block it)."""

        return self._provider is not None and is_offline_provider(self._provider)

    def provider(self, config: AssistConfig) -> Any | None:
        if self._provider is not None:
            return self._provider
        model = config.text_model
        with self._lock:
            found = self._providers.get(model)
            if found is not None:
                return found
            try:
                found = LLMProviderAdapter.deepseek(model=model)
            except Exception as error:  # noqa: BLE001 - reported as no_provider, retried next call
                from cdm_ir.vnext.credentials import redact

                self.provider_error = redact(f"{type(error).__name__}: {error}")[:200]
                return None
            self.provider_error = None
            self._providers[model] = found
            return found

    def runner(self, config: AssistConfig) -> AssistRunner:
        """The runner of ``config``'s provider, shared by ``assist.resolve`` and the background
        jobs (with the LLM cache and the audit log); each run passes its config and context."""

        provider = self.provider(config)
        key = "" if self._provider is not None else config.text_model
        with self._lock:
            if self._cache is None and self.cache_dir is not None:
                from cdm_ir.llm.cache import LLMCache

                self._cache = LLMCache(self.cache_dir)
            if self._audit is None and self.audit_path is not None:
                from cdm_ir.vnext.credentials import redact

                self._audit = AssistAuditLog(self.audit_path, redactor=redact)
            runner = self._runners.get(key)
            if runner is None or runner.provider is not provider:
                runner = self._runners[key] = AssistRunner(
                    provider,
                    config=config,
                    registry=self.registry(),
                    cache=self._cache,
                    audit=self._audit,
                    context=AssistCallContext(project_ref=self.project_ref),
                    clock=self.clock,
                )
            return runner

    @property
    def jobs(self) -> AssistJobs | None:
        """The project's background job table, None without a background or once closed."""

        if not self._background_on or self._closed:
            return None
        with self._lock:
            if self._closed:  # closed while this waited for the lock
                return None
            if self._jobs is None:
                options = self._job_options()
                self._jobs = (
                    open_jobs(self.jobs_path, **options) if self.jobs_path is not None
                    else AssistJobs(None, **options)
                )
            jobs = self._jobs
        return None if jobs.closed else jobs

    def _job_options(self) -> dict[str, Any]:
        """The options of the project's job table (``open_jobs``: whoever opens it first sets them)."""

        from cdm_ir.vnext.credentials import redact

        return {"workers": self._job_workers, "clock": self.clock, "wall_clock": self.wall_clock, "redactor": redact}

    @property
    def background(self) -> Any:
        """``assist_background.AssistBackground`` of these services: units, jobs, prewarm."""

        with self._lock:
            if self._background is None:
                from .assist_background import AssistBackground

                self._background = AssistBackground(self)
            return self._background

    def prewarm(self) -> Any:
        """Submits the enabled project and drawing tasks from a daemon thread (see
        ``AssistBackground.prewarm``); never raises, does nothing while assist is off."""

        try:
            return self.background.prewarm()
        except Exception:  # noqa: BLE001 - prewarming never fails its caller
            return None

    def close(self, timeout: float = CLOSE_JOIN_S) -> None:
        """No more jobs from these services; the table closes with its last holder
        (running jobs stop, see ``jobs``). Safe to call twice."""

        with self._lock:
            if self._closed:
                return
            self._closed = True
            jobs, self._jobs = self._jobs, None
            demands, self._demands = self._demands, None
        if demands is not None:
            demands.close()
        if jobs is not None:
            release_jobs(jobs, timeout=timeout)

    def _new_quota(self, level: str) -> SessionQuota:
        return self.config().new_session_quota(level)

    def _new_wait_quota(self, _level: str) -> SessionQuota:
        return SessionQuota(max_tool_calls=self.config().max_tool_calls_per_session, max_seconds=SESSION_MAX_WAIT_S)

    def session_quota(self, session_ref: str, level: str = "off") -> SessionQuota:
        """Model seconds of a session's synchronous runs at ``level`` (no background)."""

        return self._quotas.for_session(session_ref, level)

    def session_waits(self, session_ref: str) -> SessionQuota:
        """A session's ``assist.resolve`` calls that start model work, and the seconds its
        calls wait for jobs (one quota per session, whatever the level)."""

        return self._waits.for_session(session_ref)


__all__ = [
    "AssistBuild",
    "AssistReads",
    "AssistServices",
    "GroundView",
    "PROVENANCE",
    "ProposalBook",
    "ProposalGroup",
    "ProposalReader",
    "SCOPE_KINDS",
    "StoredProposal",
    "TASK_MODULE_FILENAME",
    "VALUE_KEY_SUFFIX",
    "candidates_basis",
    "discover_task_modules",
    "evidence_texts",
    "expected_fingerprints",
    "extractor_id_of",
    "load_task_registry",
    "proposal_groups",
    "stored_proposal",
    "subject_on_its_side",
]
