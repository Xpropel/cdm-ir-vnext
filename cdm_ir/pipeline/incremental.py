"""Stage-level input fingerprints for incremental project builds.

Each pipeline stage gets a fingerprint of (builder code version + input
file content hashes + parameters + schema version).  When the fingerprint
matches the previous build and the stage outputs still exist, the stage
is skipped and its stored manifest is reused; the project manifest marks
such stages with ``reused_from_fingerprint``.

Input and code hashes always read file bytes. The persistent cache only
records the last digest; it is not used as a size/mtime short-circuit.

Contract §4.3: each artifact manifest carries ``artifact_fingerprint`` and
``consumed_fingerprints``. ``build-state.json`` may still skip a unit, but
from wave-8 a mismatch or missing upstream fingerprint is stale and must
rebuild. Wave-7 writes the fields; ``consumed_fingerprints_stale`` is the
helper later stages call.

Files that the pipeline itself rewrites *after* downstream stages already
consumed the directory (reading_trace.json backfill, scope_bindings.json
re-emission) are excluded from directory hashing; including them would
make a no-op second build永不命中.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence


STATE_FILENAME = "build-state.json"
HASH_CACHE_FILENAME = ".hash-cache.json"
FINGERPRINT_SCHEMA_VERSION = "0.2.0"
CODE_HASH_SUFFIXES = (".py", ".md", ".json")

# Rewritten late in every build (trace backfill / scope binding re-emit);
# their content is a build artifact of the *current* run, not a stage input.
EXCLUDED_INPUT_FILENAMES = frozenset(
    {
        "reading_trace.json",
        "scope_bindings.json",
        STATE_FILENAME,
        HASH_CACHE_FILENAME,
    }
)
EXCLUDED_SUFFIXES = (".tmp",)
EXCLUDED_DIRECTORY_NAMES = frozenset({"__pycache__"})


class BuildState:
    """Fingerprint store and stage driver for one output root."""

    def __init__(self, output_root: str | Path, *, enabled: bool = True) -> None:
        self.output_root = Path(output_root).expanduser().resolve()
        self.enabled = enabled
        self.state_path = self.output_root / STATE_FILENAME
        self.hash_cache_path = self.output_root / HASH_CACHE_FILENAME
        self._stages: dict[str, dict[str, Any]] = {}
        self._hash_cache: dict[str, list[Any]] = {}
        self._code_hash_memo: dict[str, str] = {}
        self.reused_stages: list[str] = []
        self.executed_stages: list[str] = []
        if self.state_path.is_file():
            try:
                stored = json.loads(self.state_path.read_text(encoding="utf-8"))
                self._stages = dict(stored.get("stages") or {})
            except (OSError, json.JSONDecodeError):
                self._stages = {}
        if self.hash_cache_path.is_file():
            try:
                self._hash_cache = dict(
                    json.loads(self.hash_cache_path.read_text(encoding="utf-8"))
                )
            except (OSError, json.JSONDecodeError):
                self._hash_cache = {}

    def run_stage(
        self,
        name: str,
        build: Callable[[], Any],
        *,
        code_paths: Sequence[str | Path] = (),
        input_paths: Sequence[str | Path] = (),
        params: Mapping[str, Any] | None = None,
        output_paths: Sequence[str | Path] = (),
    ) -> tuple[Any, bool]:
        """Run or reuse one stage. Returns (stage result, reused flag)."""

        fingerprint = self.stage_fingerprint(
            code_paths=code_paths,
            input_paths=input_paths,
            params=params or {},
        )
        previous = self._stages.get(name)
        if (
            self.enabled
            and previous is not None
            and previous.get("fingerprint") == fingerprint
            and "result" in previous
            and _outputs_exist(output_paths)
        ):
            self.reused_stages.append(name)
            print(f"[stage] {name}: reuse", flush=True)
            return previous["result"], True

        print(f"[stage] {name}: run", flush=True)
        result = build()
        # 阶段可能回写自己的输入目录（图签阶梯改 documents/）。存写后指纹，
        # 否则第二次构建会把「阶梯之后的盘面」当成输入变化而永远 miss。
        stored_fingerprint = self.stage_fingerprint(
            code_paths=code_paths,
            input_paths=input_paths,
            params=params or {},
        )
        self._stages[name] = {
            "fingerprint": stored_fingerprint,
            "result": result,
        }
        self.executed_stages.append(name)
        self._save()
        return result, False

    def fingerprint_of(self, name: str) -> str | None:
        record = self._stages.get(name)
        return record.get("fingerprint") if record else None

    def result_of(self, name: str) -> Any | None:
        record = self._stages.get(name)
        return record.get("result") if record else None

    def remember(
        self,
        name: str,
        result: Any,
        fingerprint: str,
    ) -> None:
        """Write a stage result without running it (fingerprint migration)."""

        self._stages[name] = {"fingerprint": fingerprint, "result": result}
        if name not in self.reused_stages:
            self.reused_stages.append(name)
        self._save()

    def stage_fingerprint(
        self,
        *,
        code_paths: Sequence[str | Path],
        input_paths: Sequence[str | Path],
        params: Mapping[str, Any],
    ) -> str:
        material = {
            "fingerprint_schema": FINGERPRINT_SCHEMA_VERSION,
            "code": {
                str(path): self._code_hash(Path(path)) for path in code_paths
            },
            "inputs": {
                str(path): self._input_hash(Path(path)) for path in input_paths
            },
            "params": _canonical(params),
        }
        return hashlib.sha256(
            _canonical(material).encode("utf-8")
        ).hexdigest()

    def save_hash_cache(self) -> None:
        try:
            self.output_root.mkdir(parents=True, exist_ok=True)
            _atomic_write(
                self.hash_cache_path,
                json.dumps(self._hash_cache, ensure_ascii=False),
            )
        except OSError:
            pass

    # -- hashing internals -------------------------------------------------

    def _code_hash(self, path: Path) -> str:
        """Hash builder code and prompt assets (.py/.md/.json) below one path."""

        key = str(path)
        memo = self._code_hash_memo.get(key)
        if memo is not None:
            return memo
        digest = hashlib.sha256()
        for file_path in _iter_files(path, python_only=True):
            digest.update(str(file_path.relative_to(path) if path.is_dir() else file_path.name).encode())
            digest.update(b"\0")
            digest.update(file_path.read_bytes())
            digest.update(b"\0")
        result = digest.hexdigest()
        self._code_hash_memo[key] = result
        return result

    def _input_hash(self, path: Path) -> str:
        """Aggregate content hash of one input file or directory."""

        digest = hashlib.sha256()
        if not path.exists():
            return "absent"
        for file_path in _iter_files(path, python_only=False):
            relative = (
                str(file_path.relative_to(path)) if path.is_dir() else file_path.name
            )
            digest.update(relative.encode())
            digest.update(b"\0")
            digest.update(self._file_hash(file_path).encode())
            digest.update(b"\0")
        return digest.hexdigest()

    def _file_hash(self, path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1 << 20), b""):
                digest.update(block)
        value = digest.hexdigest()
        stat = path.stat()
        self._hash_cache[str(path)] = [stat.st_size, stat.st_mtime_ns, value]
        return value

    def _save(self) -> None:
        self.output_root.mkdir(parents=True, exist_ok=True)
        _atomic_write(
            self.state_path,
            json.dumps(
                {
                    "schema_version": FINGERPRINT_SCHEMA_VERSION,
                    "stages": self._stages,
                },
                ensure_ascii=False,
                indent=2,
            ),
        )


def consumed_fingerprints_stale(
    consumed: Mapping[str, str] | None,
    upstream_manifests: Mapping[str, Path],
) -> list[str]:
    """制品自描述指纹 vs 上游 manifest。波⑧起强制：非空则必须重跑。

    波⑦写入 consumed_fingerprints；缺 fingerprint 字段视为脏。
    """

    stale: list[str] = []
    recorded = consumed or {}
    for key, path in upstream_manifests.items():
        current = read_artifact_fingerprint(path)
        previous = recorded.get(key)
        if not current or not previous or current != previous:
            stale.append(key)
    return stale


def read_artifact_fingerprint(manifest_path: str | Path) -> str | None:
    path = Path(manifest_path)
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, Mapping):
        return None
    value = payload.get("artifact_fingerprint")
    return str(value) if value else None


def _outputs_exist(output_paths: Sequence[str | Path]) -> bool:
    """Reuse only when every output path exists and directories are non-empty."""

    for path in output_paths:
        output = Path(path)
        if not output.exists():
            return False
        if output.is_dir():
            try:
                entries = list(output.iterdir())
            except OSError:
                return False
            files = [
                entry
                for entry in entries
                if entry.is_file()
                and entry.name not in EXCLUDED_INPUT_FILENAMES
                and not entry.name.endswith(EXCLUDED_SUFFIXES)
            ]
            if not files and not any(entry.is_dir() for entry in entries):
                return False
    return True


def _iter_files(path: Path, *, python_only: bool) -> Iterable[Path]:
    if path.is_file():
        yield path
        return
    if not path.is_dir():
        return
    results: list[Path] = []
    stack = [path]
    while stack:
        current = stack.pop()
        try:
            entries = sorted(current.iterdir())
        except OSError:
            continue
        for entry in entries:
            name = entry.name
            if entry.is_dir():
                if name not in EXCLUDED_DIRECTORY_NAMES:
                    stack.append(entry)
                continue
            if name in EXCLUDED_INPUT_FILENAMES:
                continue
            if name.endswith(EXCLUDED_SUFFIXES):
                continue
            if python_only and not name.endswith(CODE_HASH_SUFFIXES):
                continue
            results.append(entry)
    yield from sorted(results)


def _canonical(value: Any) -> str:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )


def _atomic_write(path: Path, text: str) -> None:
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(path)
