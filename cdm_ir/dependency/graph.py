"""Reference-level graph: only descendants of changed inputs become stale."""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass
import json
import os
import threading
from pathlib import Path
from typing import Any, Iterable, Mapping

_GRAPH_WRITE_LOCKS: dict[str, threading.Lock] = {}
_GRAPH_WRITE_LOCKS_GUARD = threading.Lock()


def _graph_write_lock(path: Path) -> threading.Lock:
    key = str(path.resolve())
    with _GRAPH_WRITE_LOCKS_GUARD:
        lock = _GRAPH_WRITE_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _GRAPH_WRITE_LOCKS[key] = lock
        return lock


CHANGE_KINDS = frozenset((
    "ground", "action", "capability", "skill", "schema", "model", "human_revision"
))
TARGET_KINDS = frozenset(("draft", "revision", "view", "cache"))


def mandatory_consumer_dependencies(
    *,
    stable_key: str,
    canonical_ref: str,
    record_refs: Iterable[str],
    supersedes_refs: Iterable[str],
    geometry_binding_refs: Iterable[str],
    property_revision_refs: Iterable[str],
) -> dict[str, tuple[str, tuple[str, ...]]]:
    """Return the six product dependencies every canonical bundle must publish."""

    product_sources = tuple(sorted(set(record_refs) | set(supersedes_refs)))
    geometry_refs = tuple(sorted(set(geometry_binding_refs)))
    two_d_sources = tuple(sorted({canonical_ref, *geometry_refs}))
    three_d_sources = tuple(sorted(set(two_d_sources) | set(property_revision_refs)))
    geometry_consumer_sources = geometry_refs or (canonical_ref,)
    return {
        f"view:qa-answer@1:{stable_key}": ("view", product_sources),
        f"view:object-browser@1:{stable_key}": ("view", product_sources),
        f"view:2d@1:{stable_key}": ("view", two_d_sources),
        f"view:3d-readiness@1:{stable_key}": ("view", three_d_sources),
        f"view:geometry-consumer@1:{stable_key}": (
            "view", geometry_consumer_sources
        ),
        f"cache:context-bundle@1:{stable_key}": ("cache", product_sources),
    }


@dataclass(frozen=True, slots=True)
class Change:
    kind: str
    ref: str

    def __post_init__(self) -> None:
        if self.kind not in CHANGE_KINDS or not self.ref.strip():
            raise ValueError("change requires a supported kind and non-empty ref")


@dataclass(frozen=True, slots=True)
class InvalidationResult:
    changed_refs: tuple[str, ...]
    stale_draft_refs: tuple[str, ...]
    stale_revision_refs: tuple[str, ...]
    stale_view_refs: tuple[str, ...]
    stale_cache_refs: tuple[str, ...]

    @property
    def all_stale_refs(self) -> tuple[str, ...]:
        return tuple(sorted(set(
            self.stale_draft_refs + self.stale_revision_refs
            + self.stale_view_refs + self.stale_cache_refs
        )))


class DependencyGraph:
    def __init__(
        self,
        path: str | Path | None = None,
        *,
        authoritative_bundles: Iterable[Any] | None = None,
    ) -> None:
        self._dependents: dict[str, set[str]] = defaultdict(set)
        self._target_kind: dict[str, str] = {}
        self.path = Path(path).expanduser().resolve() if path is not None else None
        self._edges: set[tuple[str, str]] = set()
        if authoritative_bundles is not None:
            self.rebuild_from_bundles(authoritative_bundles)
        elif self.path is not None and self.path.is_file():
            self._load()

    def add(self, dependent_ref: str, input_refs: Iterable[str], target_kind: str) -> None:
        changed = self._add(dependent_ref, input_refs, target_kind)
        if changed and self.path is not None:
            self._write_index()

    def apply_manifest(
        self,
        manifest: Mapping[str, Any],
        *,
        failpoint: str | None = None,
    ) -> None:
        if manifest.get("manifest_version") != "1.0.0":
            raise ValueError("unsupported dependency manifest version")
        dependents, target_kind, edges = self._copy_state()
        for entry in manifest.get("entries") or ():
            self._add_to(
                dependents,
                target_kind,
                edges,
                str(entry["dependent_ref"]),
                entry.get("input_refs") or (),
                str(entry["target_kind"]),
            )
        if self.path is not None:
            self._write_index(
                failpoint=failpoint, target_kind=target_kind, edges=edges
            )
        elif failpoint == "dependency_index":
            raise RuntimeError("injected commit failure during dependency index")
        self._dependents = dependents
        self._target_kind = target_kind
        self._edges = edges

    def rebuild_from_bundles(self, bundles: Iterable[Any]) -> dict[str, object]:
        """Recreate the derived index solely from signed complete bundles."""

        dependents: dict[str, set[str]] = defaultdict(set)
        target_kind: dict[str, str] = {}
        edges: set[tuple[str, str]] = set()
        for bundle in bundles:
            manifest = bundle.dependency_manifest
            if manifest.get("manifest_version") != "1.0.0":
                raise ValueError("unsupported dependency manifest version")
            for entry in manifest.get("entries") or ():
                self._add_to(
                    dependents,
                    target_kind,
                    edges,
                    str(entry["dependent_ref"]),
                    entry.get("input_refs") or (),
                    str(entry["target_kind"]),
                )
        if self.path is not None:
            self._write_index(target_kind=target_kind, edges=edges)
        self._dependents = dependents
        self._target_kind = target_kind
        self._edges = edges
        return self.snapshot()

    def _add(
        self, dependent_ref: str, input_refs: Iterable[str], target_kind: str
    ) -> bool:
        return self._add_to(
            self._dependents, self._target_kind, self._edges,
            dependent_ref, input_refs, target_kind,
        )

    @staticmethod
    def _add_to(
        dependents: dict[str, set[str]],
        target_kind_by_ref: dict[str, str],
        edges: set[tuple[str, str]],
        dependent_ref: str,
        input_refs: Iterable[str],
        target_kind: str,
    ) -> bool:
        if target_kind not in TARGET_KINDS or not dependent_ref.strip():
            raise ValueError("dependency requires a supported target kind and reference")
        previous = target_kind_by_ref.get(dependent_ref)
        if previous is not None and previous != target_kind:
            raise ValueError("a dependency target cannot change kind")
        target_kind_by_ref[dependent_ref] = target_kind
        changed = previous is None
        for input_ref in input_refs:
            if str(input_ref).strip():
                source = str(input_ref).strip()
                dependents[source].add(dependent_ref)
                edge = (source, dependent_ref)
                if edge not in edges:
                    edges.add(edge)
                    changed = True
        return changed

    def _copy_state(self) -> tuple[
        dict[str, set[str]], dict[str, str], set[tuple[str, str]]
    ]:
        return (
            defaultdict(set, {key: set(value) for key, value in self._dependents.items()}),
            dict(self._target_kind),
            set(self._edges),
        )

    def descendants(self, changed_refs: Iterable[str]) -> set[str]:
        queue = deque(str(item) for item in changed_refs)
        seen: set[str] = set()
        while queue:
            current = queue.popleft()
            for dependent in self._dependents.get(current, ()):
                if dependent not in seen:
                    seen.add(dependent)
                    queue.append(dependent)
        return seen

    def target_kind(self, ref: str) -> str | None:
        return self._target_kind.get(ref)

    def consumers(self, source_ref: str, *, transitive: bool = True) -> tuple[str, ...]:
        """Return persisted product consumers affected by one authoritative source."""

        refs = self.descendants((source_ref,)) if transitive else set(
            self._dependents.get(source_ref, ())
        )
        return tuple(sorted(
            ref for ref in refs if self._target_kind.get(ref) in {"view", "cache"}
        ))

    def snapshot(self) -> dict[str, object]:
        return {
            "targets": len(self._target_kind),
            "edges": len(self._edges),
            "target_kinds": {
                key: self._target_kind[key] for key in sorted(self._target_kind)
            },
        }

    def _load(self) -> None:
        assert self.path is not None
        for line in self.path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            value = json.loads(line)
            target = str(value["dependent_ref"])
            kind = str(value["target_kind"])
            if kind not in TARGET_KINDS:
                raise ValueError(f"unsupported persisted dependency target kind: {kind}")
            previous = self._target_kind.get(target)
            if previous is not None and previous != kind:
                raise ValueError("persisted dependency target changed kind")
            self._target_kind[target] = kind
            for source in value.get("input_refs") or ():
                source = str(source)
                self._dependents[source].add(target)
                self._edges.add((source, target))

    def _write_index(
        self,
        *,
        failpoint: str | None = None,
        target_kind: Mapping[str, str] | None = None,
        edges: Iterable[tuple[str, str]] | None = None,
    ) -> None:
        assert self.path is not None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        target_kind_by_ref = self._target_kind if target_kind is None else target_kind
        edge_values = self._edges if edges is None else edges
        inputs_by_target: dict[str, list[str]] = defaultdict(list)
        for source, target in sorted(edge_values):
            inputs_by_target[target].append(source)
        lines = []
        for target in sorted(target_kind_by_ref):
            lines.append(json.dumps({
                "dependent_ref": target,
                "input_refs": inputs_by_target[target],
                "target_kind": target_kind_by_ref[target],
            }, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
        raw = (("\n".join(lines) + "\n") if lines else "").encode("utf-8")
        pending = self.path.with_name(
            f"{self.path.name}.pending.{os.getpid()}.{threading.get_ident()}"
        )
        with _graph_write_lock(self.path):
            descriptor = os.open(
                pending, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600
            )
            try:
                remaining = memoryview(raw)
                while remaining:
                    remaining = remaining[os.write(descriptor, remaining):]
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
            if failpoint == "dependency_index":
                pending.unlink(missing_ok=True)
                raise RuntimeError("injected commit failure during dependency index")
            os.replace(pending, self.path)
            self._fsync_directory(self.path.parent)

    @staticmethod
    def _fsync_directory(path: Path) -> None:
        descriptor = os.open(path, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


class InvalidationEngine:
    def __init__(self, graph: DependencyGraph) -> None:
        self.graph = graph

    def invalidate(self, changes: Iterable[Change]) -> InvalidationResult:
        changes = tuple(changes)
        changed_refs = tuple(sorted({item.ref for item in changes}))
        stale = self.graph.descendants(changed_refs)
        by_kind = {
            kind: tuple(sorted(ref for ref in stale if self.graph.target_kind(ref) == kind))
            for kind in TARGET_KINDS
        }
        return InvalidationResult(
            changed_refs=changed_refs,
            stale_draft_refs=by_kind["draft"],
            stale_revision_refs=by_kind["revision"],
            stale_view_refs=by_kind["view"],
            stale_cache_refs=by_kind["cache"],
        )
