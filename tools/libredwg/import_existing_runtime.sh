#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
LOCK_FILE="$PROJECT_ROOT/third_party/libredwg/UPSTREAM.lock.json"
RUNTIME_DIR="$PROJECT_ROOT/.runtime/libredwg"
SOURCE_PROJECT="${1:?usage: import_existing_runtime.sh /path/to/libredwg-dwg-parser}"
SOURCE_RUNTIME="$SOURCE_PROJECT/.runtime"
SOURCE_MANIFEST="$SOURCE_RUNTIME/runtime-manifest.json"
SOURCE_BINARY="$SOURCE_RUNTIME/install/bin/dwgread"
SOURCE_UPSTREAM="$SOURCE_PROJECT/vendor/libredwg"
SOURCE_JSMN="$SOURCE_UPSTREAM/jsmn"

[ -f "$SOURCE_MANIFEST" ] || { printf 'source manifest is missing: %s\n' "$SOURCE_MANIFEST" >&2; exit 2; }
[ -x "$SOURCE_BINARY" ] || { printf 'source dwgread is missing: %s\n' "$SOURCE_BINARY" >&2; exit 2; }
command -v git >/dev/null 2>&1 || { printf 'required command is missing: git\n' >&2; exit 2; }
mkdir -p "$RUNTIME_DIR"

IFS=$'\t' read -r EXPECTED_COMMIT EXPECTED_JSMN_COMMIT < <(
  python3 - "$LOCK_FILE" <<'PY'
import json
import pathlib
import sys

lock = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
print(f"{lock['commit']}\t{lock['jsmn_commit']}")
PY
)
ACTUAL_COMMIT="$(git -C "$SOURCE_UPSTREAM" rev-parse HEAD 2>/dev/null)" \
  || { printf 'source LibreDWG repository is unavailable: %s\n' "$SOURCE_UPSTREAM" >&2; exit 2; }
ACTUAL_JSMN_COMMIT="$(git -C "$SOURCE_JSMN" rev-parse HEAD 2>/dev/null)" \
  || { printf 'source jsmn repository is unavailable: %s\n' "$SOURCE_JSMN" >&2; exit 2; }
[ "$ACTUAL_COMMIT" = "$EXPECTED_COMMIT" ] \
  || { printf 'source LibreDWG commit mismatch: %s\n' "$ACTUAL_COMMIT" >&2; exit 2; }
[ "$ACTUAL_JSMN_COMMIT" = "$EXPECTED_JSMN_COMMIT" ] \
  || { printf 'source jsmn commit mismatch: %s\n' "$ACTUAL_JSMN_COMMIT" >&2; exit 2; }
git -C "$SOURCE_UPSTREAM" diff --quiet --ignore-submodules=none \
  || { printf 'source LibreDWG repository has tracked changes\n' >&2; exit 2; }
git -C "$SOURCE_UPSTREAM" diff --cached --quiet --ignore-submodules=none \
  || { printf 'source LibreDWG repository has staged changes\n' >&2; exit 2; }
git -C "$SOURCE_JSMN" diff --quiet \
  || { printf 'source jsmn repository has tracked changes\n' >&2; exit 2; }
git -C "$SOURCE_JSMN" diff --cached --quiet \
  || { printf 'source jsmn repository has staged changes\n' >&2; exit 2; }

python3 - "$LOCK_FILE" "$SOURCE_MANIFEST" "$SOURCE_BINARY" <<'PY'
import hashlib
import json
import pathlib
import sys

lock_path, manifest_path, binary_path = map(pathlib.Path, sys.argv[1:])
lock = json.loads(lock_path.read_text(encoding="utf-8"))
manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
for key in ("version", "commit", "jsmn_commit"):
    if manifest.get(key) != lock.get(key):
        raise SystemExit(
            f"source runtime {key} mismatch: expected {lock.get(key)}, got {manifest.get(key)}"
        )
if manifest.get("build_source") != "clean_git_archives":
    raise SystemExit(
        f"source runtime has unsupported build provenance: {manifest.get('build_source')}"
    )
actual = hashlib.sha256(binary_path.read_bytes()).hexdigest()
if manifest.get("binary_sha256") != actual:
    raise SystemExit(
        f"source runtime binary hash mismatch: expected {manifest.get('binary_sha256')}, got {actual}"
    )
PY

STAGE_DIR="$(mktemp -d "$RUNTIME_DIR/.import.XXXXXX")"
trap 'rm -rf "$STAGE_DIR"' EXIT
cp -R "$SOURCE_RUNTIME/install" "$STAGE_DIR/install"
IMPORTED_BINARY="$STAGE_DIR/install/bin/dwgread"

python3 - "$LOCK_FILE" "$IMPORTED_BINARY" "$STAGE_DIR/runtime-manifest.json" <<'PY'
import hashlib
import json
import pathlib
import platform
import subprocess
import sys

lock_path, binary_path, output_path = map(pathlib.Path, sys.argv[1:])
lock = json.loads(lock_path.read_text(encoding="utf-8"))
version_output = subprocess.run(
    [str(binary_path), "--version"], check=True, capture_output=True, text=True
)
version_text = (version_output.stdout + version_output.stderr).strip()
if lock["version"] not in version_text:
    raise SystemExit(f"imported dwgread version mismatch: {version_text}")
archives = lock["source_archives"]
manifest = {
    "engine": "libredwg",
    "version": lock["version"],
    "commit": lock["commit"],
    "jsmn_commit": lock["jsmn_commit"],
    "binary": "install/bin/dwgread",
    "binary_path_kind": "runtime_manifest_relative",
    "binary_sha256": hashlib.sha256(binary_path.read_bytes()).hexdigest(),
    "libredwg_archive_sha256": archives["libredwg"]["sha256"],
    "jsmn_archive_sha256": archives["jsmn"]["sha256"],
    "architecture": platform.platform(),
    "dynamic_dependencies": [],
    "build_source": "imported_verified_pinned_runtime",
}
output_path.write_text(
    json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
    encoding="utf-8",
)
PY

PREVIOUS_DIR="$RUNTIME_DIR/.previous.$$"
if [ -d "$RUNTIME_DIR/install" ]; then
  mv "$RUNTIME_DIR/install" "$PREVIOUS_DIR"
fi
mv "$STAGE_DIR/install" "$RUNTIME_DIR/install"
mv "$STAGE_DIR/runtime-manifest.json" "$RUNTIME_DIR/runtime-manifest.json"
rm -rf "$PREVIOUS_DIR"

printf 'imported verified LibreDWG runtime: %s\n' "$RUNTIME_DIR/install/bin/dwgread"
