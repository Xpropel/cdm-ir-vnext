#!/usr/bin/env python3
"""Build the competition source ZIP from an explicit, audited allowlist."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import sys
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Iterable


PROJECT_ROOT = Path(__file__).resolve().parent.parent
ARCHIVE_ROOT = "cdm-ir-vnext"
FIXED_ZIP_TIME = (2026, 8, 30, 0, 0, 0)
DEFAULT_OUTPUT = PROJECT_ROOT / ".runtime" / "submission" / "cdm-ir-vnext-submission.zip"

ROOT_FILES = (
    ".drawing-gate.json.example",
    ".gitignore",
    "cadh",
    "README.md",
    "pyproject.toml",
    "requirements.txt",
    "uv.lock",
)
ROOT_DIRS = (
    "cdm_ir",
    "desktop",
    "libredwg_parser",
    "schemas",
    "tests",
    "tools",
)
# Beware: pruning by directory *name* once deleted the L0 source package
# ``cdm_ir/artifacts`` together with generated output ``artifacts/`` dirs, which
# broke ``python -m cdm_ir`` in the shipped ZIP.  The allowlisted ROOT_DIRS above
# never contain a top-level output ``artifacts/`` directory, so the name is not
# pruned here; the L0 module is also pinned in REQUIRED_PATHS below.
GLOBAL_PRUNED_DIRS = {
    ".git",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".venv",
    "__pycache__",
    "build",
    "dist",
    "node_modules",
    "out",
}
GLOBAL_EXCLUDED_NAMES = {
    ".DS_Store",
    ".tsbuildinfo",
    "AGENTS.md",
    "CLAUDE.md",
}
GLOBAL_EXCLUDED_SUFFIXES = {
    ".log",
    ".pyc",
    ".pyo",
    ".swp",
    ".temp",
    ".tmp",
    ".tsbuildinfo",
}

DSH_ROOT_FILES = (
    "LICENSE",
    "THIRD_PARTY_NOTICES.md",
    "package.json",
    "pnpm-lock.yaml",
    "pnpm-workspace.yaml",
    "scripts/install-lefthook.mjs",
    "tsconfig.base.client.json",
    "tsconfig.base.json",
    "tsconfig.client.json",
    "tsconfig.host.json",
    "tsconfig.json",
)
DSH_SOURCE_DIRS = (
    "apps/cli",
    "apps/web",
    "native/landlock-run",
    "packages",
    "patches",
    "vendor",
)
DSH_PRUNED_DIRS = GLOBAL_PRUNED_DIRS | {
    "__tests__",
    "coverage",
    "snapshots",
    "test",
    "tests",
}
DSH_EXCLUDED_SUFFIXES = GLOBAL_EXCLUDED_SUFFIXES | {".map"}

REQUIRED_PATHS = (
    "README.md",
    "cdm_ir/__init__.py",
    "cdm_ir/artifacts/__init__.py",
    "cdm_ir/artifacts/builder.py",
    "cdm_ir/plan/annotator.py",
    "cdm_ir/capabilities/review_tools.py",
    "libredwg_parser/cli.py",
    "schemas/vnext/core-record.schema.json",
    "tests/test_smoke.py",
    "desktop/package.json",
    "desktop/dsh/scripts/start-host.mjs",
    "desktop/dsh/plugins/cad-tools/src/index.ts",
    "third_party/libredwg/UPSTREAM.lock.json",
    "third_party/libredwg/upstream/libredwg-e405fcff2eaf.tar.gz",
    "third_party/deepseek-harness/package.json",
    "third_party/deepseek-harness/pnpm-lock.yaml",
    "third_party/deepseek-harness/apps/cli/src/bin.ts",
    "third_party/deepseek-harness/vendor/cordis/package.json",
)


@dataclass(frozen=True)
class PayloadFile:
    source: Path
    relative: PurePosixPath
    size: int
    mode: int


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def keep_file(path: Path, *, excluded_suffixes: set[str]) -> bool:
    if path.name in GLOBAL_EXCLUDED_NAMES:
        return False
    if path.name.casefold().startswith("readme"):
        return False
    if path.name.casefold() == "vendor.md":
        return False
    return path.suffix.lower() not in excluded_suffixes


def walk_tree(
    source_root: Path,
    relative_root: PurePosixPath,
    *,
    pruned_dirs: set[str],
    excluded_suffixes: set[str],
) -> Iterable[tuple[Path, PurePosixPath]]:
    for current_value, directories, files in os.walk(source_root, followlinks=False):
        current = Path(current_value)
        directories[:] = sorted(
            name for name in directories if name not in pruned_dirs
        )
        for name in sorted(files):
            source = current / name
            if not keep_file(source, excluded_suffixes=excluded_suffixes):
                continue
            if source.is_symlink():
                raise ValueError(f"submission source contains a symlink: {source}")
            if not source.is_file():
                continue
            nested = source.relative_to(source_root)
            yield source, relative_root / PurePosixPath(nested.as_posix())


def collect_candidates() -> dict[PurePosixPath, Path]:
    candidates: dict[PurePosixPath, Path] = {}

    def add(source: Path, relative: PurePosixPath) -> None:
        if not source.is_file():
            raise FileNotFoundError(f"required submission source is missing: {source}")
        previous = candidates.setdefault(relative, source)
        if previous != source:
            raise ValueError(f"duplicate submission path: {relative}")

    for value in ROOT_FILES:
        add(PROJECT_ROOT / value, PurePosixPath(value))
    for value in ROOT_DIRS:
        source_root = PROJECT_ROOT / value
        for source, relative in walk_tree(
            source_root,
            PurePosixPath(value),
            pruned_dirs=GLOBAL_PRUNED_DIRS,
            excluded_suffixes=GLOBAL_EXCLUDED_SUFFIXES,
        ):
            add(source, relative)

    libredwg_root = PROJECT_ROOT / "third_party" / "libredwg"
    for source, relative in walk_tree(
        libredwg_root,
        PurePosixPath("third_party/libredwg"),
        pruned_dirs=GLOBAL_PRUNED_DIRS,
        excluded_suffixes=GLOBAL_EXCLUDED_SUFFIXES,
    ):
        add(source, relative)

    vendor_lock = PROJECT_ROOT / "third_party" / "deepseek-harness.vendor.json"
    add(vendor_lock, PurePosixPath("third_party/deepseek-harness.vendor.json"))
    dsh_root = PROJECT_ROOT / "third_party" / "deepseek-harness"
    for value in DSH_ROOT_FILES:
        add(dsh_root / value, PurePosixPath("third_party/deepseek-harness") / value)
    for value in DSH_SOURCE_DIRS:
        source_root = dsh_root / value
        for source, relative in walk_tree(
            source_root,
            PurePosixPath("third_party/deepseek-harness") / value,
            pruned_dirs=DSH_PRUNED_DIRS,
            excluded_suffixes=DSH_EXCLUDED_SUFFIXES,
        ):
            add(source, relative)
    return candidates


def payload_files(candidates: dict[PurePosixPath, Path]) -> list[PayloadFile]:
    payload: list[PayloadFile] = []
    for relative, source in sorted(candidates.items(), key=lambda item: str(item[0])):
        source_stat = source.stat()
        mode = stat.S_IMODE(source_stat.st_mode)
        payload.append(
            PayloadFile(
                source=source,
                relative=relative,
                size=source_stat.st_size,
                mode=mode,
            )
        )
    return payload


def validate_payload(payload: list[PayloadFile], max_uncompressed_bytes: int) -> None:
    relative_paths = {str(item.relative) for item in payload}
    missing = [path for path in REQUIRED_PATHS if path not in relative_paths]
    if missing:
        raise ValueError(f"submission payload is missing required paths: {missing}")
    forbidden_tokens = (
        "/.git/",
        "/.parse/",
        "/.runtime/",
        "/data/",
        "/node_modules/",
        "/outputs/",
    )
    leaked = [
        path
        for path in relative_paths
        if any(token in f"/{path}/" for token in forbidden_tokens)
    ]
    if leaked:
        raise ValueError(f"forbidden paths leaked into submission: {leaked[:10]}")
    total = sum(item.size for item in payload)
    if total > max_uncompressed_bytes:
        raise ValueError(
            f"submission payload is too large: {total} > {max_uncompressed_bytes} bytes"
        )
    validate_dsh_workspace(payload)


def validate_dsh_workspace(payload: list[PayloadFile]) -> None:
    prefix = "third_party/deepseek-harness/"
    package_files = [
        item for item in payload if str(item.relative).startswith(prefix) and item.relative.name == "package.json"
    ]
    package_names: set[str] = set()
    documents: list[tuple[PayloadFile, dict[str, object]]] = []
    for item in package_files:
        document = json.loads(item.source.read_text(encoding="utf-8"))
        if not isinstance(document, dict):
            raise ValueError(f"DSH package manifest must be an object: {item.relative}")
        name = document.get("name")
        if isinstance(name, str):
            package_names.add(name)
        documents.append((item, document))
    unresolved: list[str] = []
    for item, document in documents:
        for field in (
            "dependencies",
            "devDependencies",
            "optionalDependencies",
            "peerDependencies",
        ):
            values = document.get(field)
            if not isinstance(values, dict):
                continue
            for name, version in values.items():
                if isinstance(version, str) and version.startswith("workspace:") and name not in package_names:
                    unresolved.append(f"{item.relative}:{field}:{name}")
    if unresolved:
        raise ValueError(f"DSH workspace dependency closure is incomplete: {unresolved[:20]}")


def zip_info(relative: PurePosixPath, mode: int) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(f"{ARCHIVE_ROOT}/{relative.as_posix()}", FIXED_ZIP_TIME)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.create_system = 3
    info.external_attr = (mode & 0xFFFF) << 16
    return info


def write_archive(output: Path, payload: list[PayloadFile]) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        raise FileExistsError(f"output already exists: {output}; pass a new --output path")
    file_descriptor, temporary_value = tempfile.mkstemp(
        prefix=f".{output.name}.", suffix=".tmp", dir=output.parent
    )
    os.close(file_descriptor)
    temporary = Path(temporary_value)
    try:
        with zipfile.ZipFile(
            temporary, mode="w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
        ) as archive:
            for item in payload:
                archive.writestr(zip_info(item.relative, item.mode), item.source.read_bytes())
        os.replace(temporary, output)
        output.chmod(0o644)
    finally:
        if temporary.exists():
            temporary.unlink()


def verify_archive(path: Path, payload: list[PayloadFile]) -> None:
    with zipfile.ZipFile(path) as archive:
        corrupt = archive.testzip()
        if corrupt is not None:
            raise ValueError(f"ZIP integrity check failed at: {corrupt}")
        names = archive.namelist()
        if len(names) != len(set(names)):
            raise ValueError("ZIP contains duplicate member names")
        expected = {f"{ARCHIVE_ROOT}/{item.relative.as_posix()}" for item in payload}
        actual = set(names)
        if expected != actual:
            extra = sorted(actual - expected)
            missing = sorted(expected - actual)
            raise ValueError(
                f"ZIP payload closure mismatch: extra={extra[:10]}, missing={missing[:10]}"
            )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--max-uncompressed-mb", type=int, default=250)
    return parser


def main(argv: list[str] | None = None) -> int:
    arguments = build_parser().parse_args(argv)
    if arguments.max_uncompressed_mb < 1:
        raise ValueError("--max-uncompressed-mb must be positive")
    candidates = collect_candidates()
    payload = payload_files(candidates)
    validate_payload(payload, arguments.max_uncompressed_mb * 1024 * 1024)
    output = arguments.output.expanduser().resolve()
    write_archive(output, payload)
    verify_archive(output, payload)
    result = {
        "status": "ok",
        "output": str(output),
        "zip_bytes": output.stat().st_size,
        "zip_sha256": sha256_file(output),
        "payload_files": len(payload),
        "payload_uncompressed_bytes": sum(item.size for item in payload),
    }
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, json.JSONDecodeError) as error:
        print(f"error: {error}", file=sys.stderr)
        raise SystemExit(2) from error
