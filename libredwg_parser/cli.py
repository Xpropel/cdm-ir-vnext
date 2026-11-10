"""Command-line entry points for the independent LibreDWG parser project."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any, Iterable

from . import PARSER_NAME, SCHEMA_VERSION
from .analysis import (
    AnalysisError,
    build_analysis_package,
    query_analysis_records,
    validate_analysis_dir,
)
from .cad_ir import (
    DEFAULT_CHUNK_BYTES,
    CadIrError,
    build_ir_package,
    query_ir_records,
    validate_ir_dir,
)
from .normalize import (
    NormalizationError,
    normalize_export,
    normalize_handle,
    sha256_file,
)


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_RESULT_ROOT = PROJECT_ROOT / ".parse" / "result-libre"
LIBREDWG_RUNTIME = PROJECT_ROOT / ".runtime" / "libredwg"
DEFAULT_DWGREAD = LIBREDWG_RUNTIME / "install" / "bin" / "dwgread"
RUNTIME_MANIFEST = LIBREDWG_RUNTIME / "runtime-manifest.json"
UPSTREAM_ROOT = PROJECT_ROOT / "third_party" / "libredwg"
UPSTREAM_LOCK = UPSTREAM_ROOT / "UPSTREAM.lock.json"


def default_parse_output(source_dwg: Path) -> Path:
    source_dwg = source_dwg.expanduser().resolve()
    return DEFAULT_RESULT_ROOT / f"{source_dwg.stem}--{sha256_file(source_dwg)[:12]}"


def load_lock() -> dict[str, Any]:
    value = json.loads(UPSTREAM_LOCK.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("UPSTREAM.lock.json must contain an object")
    return value


def resolve_dwgread(explicit: Path | None) -> Path:
    candidate = explicit or DEFAULT_DWGREAD
    candidate = candidate.expanduser().resolve()
    if not candidate.is_file() or not os.access(candidate, os.X_OK):
        raise ValueError(
            f"dwgread runtime is unavailable: {candidate}; "
            "run ./tools/libredwg/build_runtime.sh or pass --dwgread"
        )
    return candidate


def runtime_version(dwgread: Path) -> str:
    completed = subprocess.run(
        [str(dwgread), "--version"],
        check=False,
        capture_output=True,
        text=True,
    )
    output = (completed.stdout + completed.stderr).strip()
    if completed.returncode != 0:
        raise ValueError(f"dwgread --version failed: {output}")
    return output


def verify_upstream(lock: dict[str, Any]) -> dict[str, str]:
    archives = lock.get("source_archives")
    if not isinstance(archives, dict):
        raise ValueError("UPSTREAM.lock.json source_archives must be an object")
    verified: dict[str, str] = {
        "commit": str(lock.get("commit") or ""),
        "jsmn_commit": str(lock.get("jsmn_commit") or ""),
    }
    for key in ("libredwg", "jsmn"):
        record = archives.get(key)
        if not isinstance(record, dict):
            raise ValueError(f"source archive metadata is missing: {key}")
        relative = str(record.get("path") or "").strip()
        expected = str(record.get("sha256") or "").strip()
        archive = (UPSTREAM_ROOT / relative).resolve()
        try:
            archive.relative_to(UPSTREAM_ROOT.resolve())
        except ValueError as error:
            raise ValueError(f"source archive escapes third_party root: {relative}") from error
        if not archive.is_file():
            raise ValueError(f"pinned source archive is missing: {archive}")
        actual = sha256_file(archive)
        if not expected or actual != expected:
            raise ValueError(
                f"pinned source archive hash mismatch for {key}: "
                f"expected {expected}, got {actual}"
            )
        verified[f"{key}_archive_sha256"] = actual
    return verified


def verify_runtime(dwgread: Path, lock: dict[str, Any]) -> dict[str, Any]:
    version = runtime_version(dwgread)
    expected_version = str(lock.get("version", ""))
    if expected_version not in version:
        raise ValueError(
            f"runtime version does not match lock {expected_version}: {version}"
        )
    binary_sha256 = sha256_file(dwgread)
    result: dict[str, Any] = {
        "path": str(dwgread),
        "version": version,
        "binary_sha256": binary_sha256,
        "source_binding": "external_version_only",
    }
    if dwgread.resolve() != DEFAULT_DWGREAD.resolve():
        return result
    if not RUNTIME_MANIFEST.is_file():
        raise ValueError(
            f"project runtime manifest is missing: {RUNTIME_MANIFEST}; "
            "run ./tools/libredwg/build_runtime.sh"
        )
    manifest = json.loads(RUNTIME_MANIFEST.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        raise ValueError(f"project runtime manifest must be an object: {RUNTIME_MANIFEST}")
    expected = {
        "version": expected_version,
        "commit": str(lock.get("commit", "")),
        "jsmn_commit": str(lock.get("jsmn_commit", "")),
        "binary_sha256": binary_sha256,
        "libredwg_archive_sha256": str(
            ((lock.get("source_archives") or {}).get("libredwg") or {}).get("sha256")
            or ""
        ),
        "jsmn_archive_sha256": str(
            ((lock.get("source_archives") or {}).get("jsmn") or {}).get("sha256")
            or ""
        ),
    }
    mismatches = {
        key: {"expected": value, "actual": manifest.get(key)}
        for key, value in expected.items()
        if manifest.get(key) != value
    }
    if mismatches:
        raise ValueError(f"project runtime manifest mismatch: {mismatches}")
    manifest_binary_value = str(manifest.get("binary", "")).strip()
    manifest_binary_raw = Path(manifest_binary_value).expanduser()
    manifest_binary = (
        manifest_binary_raw.resolve()
        if manifest_binary_raw.is_absolute()
        else (RUNTIME_MANIFEST.parent / manifest_binary_raw).resolve()
    )
    if manifest_binary != dwgread.resolve():
        # 0.1 manifests wrote an absolute project path. A moved workspace is still
        # the same pinned build when commit, version and the current binary hash all
        # match; relative paths remain strict so a malformed new manifest cannot
        # silently select another runtime.
        if not manifest_binary_raw.is_absolute():
            raise ValueError(
                f"project runtime manifest points to another binary: {manifest_binary}"
            )
        result["runtime_location_status"] = "verified_relocated_legacy_manifest"
    else:
        result["runtime_location_status"] = "verified_manifest_location"
    result["source_binding"] = "verified_project_build"
    result["build_manifest"] = str(RUNTIME_MANIFEST)
    return result


def temporary_output(target: Path) -> Path:
    if target.exists():
        raise ValueError(f"output path already exists: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    return target.parent / f".{target.name}.{uuid.uuid4().hex}.tmp"


def publish(temporary: Path, target: Path) -> None:
    if target.exists():
        raise ValueError(f"output path appeared during export: {target}")
    os.replace(temporary, target)


def normalize_command(
    raw_source: Path, target: Path, source_dwg: Path | None
) -> dict[str, Any]:
    if not raw_source.is_file():
        raise ValueError(f"LibreDWG JSON does not exist: {raw_source}")
    if source_dwg is not None and not source_dwg.is_file():
        raise ValueError(f"source DWG does not exist: {source_dwg}")
    temporary = temporary_output(target)
    try:
        raw_dir = temporary / "raw"
        raw_dir.mkdir(parents=True)
        raw_target = raw_dir / "libredwg.json"
        shutil.copy2(raw_source, raw_target)
        result = normalize_export(
            raw_target,
            temporary,
            source_dwg=source_dwg,
            upstream_lock=load_lock(),
            source_relation="declared_unverified" if source_dwg else "not_provided",
        )
        publish(temporary, target)
        return result
    except Exception:
        shutil.rmtree(temporary, ignore_errors=True)
        raise


def parse_command(
    source_dwg: Path, target: Path, explicit_dwgread: Path | None
) -> dict[str, Any]:
    if not source_dwg.is_file() or source_dwg.suffix.lower() != ".dwg":
        raise ValueError(f"input must be an existing .dwg file: {source_dwg}")
    lock = load_lock()
    dwgread = resolve_dwgread(explicit_dwgread)
    runtime = verify_runtime(dwgread, lock)
    if runtime["source_binding"] == "verified_project_build":
        verify_upstream(lock)
    source_before = sha256_file(source_dwg)
    temporary = temporary_output(target)
    try:
        raw_dir = temporary / "raw"
        raw_dir.mkdir(parents=True)
        raw_target = raw_dir / "libredwg.json"
        command = [str(dwgread), "-O", "JSON", "-o", str(raw_target), str(source_dwg)]
        completed = subprocess.run(command, check=False, capture_output=True)
        (temporary / "dwgread.stdout.log").write_bytes(completed.stdout)
        (temporary / "dwgread.stderr.log").write_bytes(completed.stderr)
        if completed.returncode != 0 or not raw_target.is_file():
            stderr_tail = completed.stderr.decode("utf-8", errors="replace")[-2000:].strip()
            detail = f"; stderr: {stderr_tail}" if stderr_tail else ""
            raise RuntimeError(
                f"dwgread failed with exit code {completed.returncode}{detail}"
            )
        source_after = sha256_file(source_dwg)
        if source_after != source_before:
            raise RuntimeError("source DWG changed while it was being parsed")
        result = normalize_export(
            raw_target,
            temporary,
            source_dwg=source_dwg,
            upstream_lock=lock,
            source_relation="captured_by_pipeline",
        )
        source_final = sha256_file(source_dwg)
        if source_final != source_before:
            raise RuntimeError("source DWG changed before the export was published")
        result["manifest"]["runtime"] = runtime
        manifest_path = temporary / "manifest.json"
        manifest_path.write_text(
            json.dumps(result["manifest"], ensure_ascii=False, indent=2, sort_keys=True)
            + "\n",
            encoding="utf-8",
        )
        publish(temporary, target)
        return result
    except Exception:
        shutil.rmtree(temporary, ignore_errors=True)
        raise


def compact(record: dict[str, Any]) -> dict[str, Any]:
    return {
        key: record.get(key)
        for key in (
            "handle",
            "record_kind",
            "dxf",
            "class",
            "application",
            "layer",
            "block",
            "text",
            "is_unknown",
            "raw_ref",
        )
    }


def validate_export_dir(export_dir: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    documents: dict[str, dict[str, Any]] = {}
    for name in ("manifest.json", "summary.json", "export_state.json"):
        path = export_dir / name
        if not path.is_file():
            raise ValueError(f"LibreDWG export file is missing: {path}")
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict):
            raise ValueError(f"LibreDWG export file must contain an object: {path}")
        documents[name] = value
    for name, value in documents.items():
        identity = (
            value.get("engine"),
            value.get("schema_version"),
            value.get("parser"),
        )
        expected = ("libredwg", SCHEMA_VERSION, PARSER_NAME)
        if identity != expected:
            raise ValueError(
                f"{name} is not a compatible LibreDWG export: "
                f"expected {expected}, got {identity}"
            )
    manifest = documents["manifest.json"]
    state = documents["export_state.json"]
    if manifest.get("export_succeeded") is not True:
        raise ValueError("LibreDWG manifest is not marked complete")
    if (
        state.get("export_succeeded") is not True
        or state.get("status") != "complete"
        or state.get("phase") != "complete"
    ):
        raise ValueError("LibreDWG export state is not complete")
    if not (export_dir / "objects.jsonl").is_file():
        raise ValueError(f"objects.jsonl is missing: {export_dir}")
    return manifest, documents["summary.json"]


def query_records(
    export_dir: Path,
    *,
    handle: str | None,
    dxf: str | None,
    class_name: str | None,
    layer: str | None,
    text_value: str | None,
    unknown_only: bool,
    limit: int,
) -> dict[str, Any]:
    validate_export_dir(export_dir)
    path = export_dir / "objects.jsonl"
    expected_handle = normalize_handle(handle) if handle else None
    if handle and not expected_handle:
        raise ValueError(f"invalid hexadecimal handle: {handle}")
    expected_dxf = dxf.upper() if dxf else None
    class_fold = class_name.casefold() if class_name else None
    layer_fold = layer.casefold() if layer else None
    text_fold = text_value.casefold() if text_value else None
    records: list[dict[str, Any]] = []
    matched = 0
    with path.open("r", encoding="utf-8") as stream:
        for line in stream:
            record = json.loads(line)
            if expected_handle and record.get("handle") != expected_handle:
                continue
            if expected_dxf and str(record.get("dxf", "")).upper() != expected_dxf:
                continue
            if class_fold and class_fold not in str(record.get("class", "")).casefold():
                continue
            if layer_fold and layer_fold not in str(record.get("layer", "")).casefold():
                continue
            if text_fold and text_fold not in str(record.get("text") or "").casefold():
                continue
            if unknown_only and record.get("is_unknown") is not True:
                continue
            matched += 1
            if len(records) < limit:
                records.append(compact(record))
    return {
        "engine": "libredwg",
        "matched": matched,
        "returned": len(records),
        "truncated": matched > len(records),
        "records": records,
    }


def print_json(value: Any) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Independent native DWG parsing through GNU LibreDWG"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    preflight = subparsers.add_parser("preflight", help="verify the pinned runtime")
    preflight.add_argument("--dwgread", type=Path)

    parse = subparsers.add_parser("parse", help="decode and normalize a DWG")
    parse.add_argument("input", type=Path)
    parse.add_argument(
        "--output",
        type=Path,
        help=f"output directory (default: {DEFAULT_RESULT_ROOT}/<drawing>--<sha256>)",
    )
    parse.add_argument("--dwgread", type=Path)

    normalize = subparsers.add_parser(
        "normalize", help="normalize an existing LibreDWG JSON"
    )
    normalize.add_argument("input", type=Path)
    normalize.add_argument("--output", type=Path, required=True)
    normalize.add_argument("--source-dwg", type=Path)

    describe = subparsers.add_parser("describe", help="show export capabilities")
    describe.add_argument("export_dir", type=Path)

    query = subparsers.add_parser("query", help="query compact normalized objects")
    query.add_argument("export_dir", type=Path)
    query.add_argument("--handle")
    query.add_argument("--dxf")
    query.add_argument("--class-name")
    query.add_argument("--layer")
    query.add_argument("--text")
    query.add_argument("--unknown-only", action="store_true")
    query.add_argument("--limit", type=int, default=50)

    analyze = subparsers.add_parser(
        "analyze",
        help="materialize world occurrences, sheets, and title-block candidates",
    )
    analyze.add_argument("export_dir", type=Path)
    analyze.add_argument("--output", type=Path, required=True)
    analyze.add_argument("--root-space-name", default="*Model_Space")
    analyze.add_argument("--root-space-handle")

    analysis_describe = subparsers.add_parser(
        "analysis-describe", help="show a derived analysis package"
    )
    analysis_describe.add_argument("analysis_dir", type=Path)

    analysis_query = subparsers.add_parser(
        "analysis-query", help="query world occurrences globally or by sheet"
    )
    analysis_query.add_argument("analysis_dir", type=Path)
    analysis_query.add_argument("--sheet-id")
    analysis_query.add_argument("--path")
    analysis_query.add_argument("--handle")
    analysis_query.add_argument("--dxf")
    analysis_query.add_argument("--layer")
    analysis_query.add_argument("--text")
    analysis_query.add_argument("--limit", type=int, default=50)

    build_ir = subparsers.add_parser(
        "build-ir",
        help="build a compact content-addressed CAD intermediate representation",
    )
    build_ir.add_argument("export_dir", type=Path)
    build_ir.add_argument("--output", type=Path, required=True)
    build_ir.add_argument(
        "--chunk-bytes",
        type=int,
        default=DEFAULT_CHUNK_BYTES,
        help=f"serialized array chunk threshold (default: {DEFAULT_CHUNK_BYTES})",
    )

    ir_describe = subparsers.add_parser(
        "ir-describe", help="validate and show a CAD-IR package"
    )
    ir_describe.add_argument("ir_dir", type=Path)
    ir_describe.add_argument("--verify-hashes", action="store_true")

    ir_query = subparsers.add_parser(
        "ir-query", help="query CAD-IR objects or spatial occurrences"
    )
    ir_query.add_argument("ir_dir", type=Path)
    ir_query.add_argument(
        "--scope", choices=("objects", "occurrences"), default="objects"
    )
    ir_query.add_argument("--handle")
    ir_query.add_argument("--dxf")
    ir_query.add_argument("--layer")
    ir_query.add_argument("--text")
    ir_query.add_argument("--relation-type")
    ir_query.add_argument(
        "--bbox",
        nargs=4,
        type=float,
        metavar=("MIN_X", "MIN_Y", "MAX_X", "MAX_Y"),
    )
    ir_query.add_argument("--limit", type=int, default=50)
    return parser


def main(argv: Iterable[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        if args.command == "preflight":
            dwgread = resolve_dwgread(args.dwgread)
            lock = load_lock()
            upstream = verify_upstream(lock)
            runtime = verify_runtime(dwgread, lock)
            print_json(
                {
                    "status": "ok",
                    "engine": "libredwg",
                    "runtime": runtime,
                    "upstream": upstream,
                }
            )
        elif args.command == "parse":
            source = args.input.resolve()
            output = args.output.resolve() if args.output else default_parse_output(source)
            result = parse_command(source, output, args.dwgread)
            print_json(result["summary"])
        elif args.command == "normalize":
            source = args.source_dwg.resolve() if args.source_dwg else None
            result = normalize_command(args.input.resolve(), args.output.resolve(), source)
            print_json(result["summary"])
        elif args.command == "describe":
            manifest, summary = validate_export_dir(args.export_dir)
            print_json({"manifest": manifest, "summary": summary})
        elif args.command == "query":
            if args.limit < 1 or args.limit > 1000:
                raise ValueError("--limit must be between 1 and 1000")
            print_json(
                query_records(
                    args.export_dir,
                    handle=args.handle,
                    dxf=args.dxf,
                    class_name=args.class_name,
                    layer=args.layer,
                    text_value=args.text,
                    unknown_only=args.unknown_only,
                    limit=args.limit,
                )
            )
        elif args.command == "analyze":
            validate_export_dir(args.export_dir)
            root_handle = (
                normalize_handle(args.root_space_handle)
                if args.root_space_handle
                else None
            )
            if args.root_space_handle and not root_handle:
                raise ValueError(
                    f"invalid hexadecimal root-space handle: {args.root_space_handle}"
                )
            result = build_analysis_package(
                args.export_dir,
                args.output,
                root_space_name=args.root_space_name,
                root_space_handle=root_handle,
            )
            print_json(result["summary"])
        elif args.command == "analysis-describe":
            manifest, summary = validate_analysis_dir(args.analysis_dir)
            print_json({"manifest": manifest, "summary": summary})
        elif args.command == "analysis-query":
            print_json(
                query_analysis_records(
                    args.analysis_dir,
                    sheet_id=args.sheet_id,
                    occurrence_path=args.path,
                    handle=args.handle,
                    dxf=args.dxf,
                    layer=args.layer,
                    text_value=args.text,
                    limit=args.limit,
                )
            )
        elif args.command == "build-ir":
            result = build_ir_package(
                args.export_dir,
                args.output,
                chunk_bytes=args.chunk_bytes,
            )
            print_json(result["summary"])
        elif args.command == "ir-describe":
            manifest, summary = validate_ir_dir(
                args.ir_dir, verify_hashes=args.verify_hashes
            )
            print_json({"manifest": manifest, "summary": summary})
        elif args.command == "ir-query":
            print_json(
                query_ir_records(
                    args.ir_dir,
                    scope=args.scope,
                    handle=args.handle,
                    dxf=args.dxf,
                    layer=args.layer,
                    text_value=args.text,
                    bbox=args.bbox,
                    relation_type=args.relation_type,
                    limit=args.limit,
                )
            )
        return 0
    except (
        OSError,
        ValueError,
        RuntimeError,
        AnalysisError,
        CadIrError,
        NormalizationError,
        json.JSONDecodeError,
    ) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
