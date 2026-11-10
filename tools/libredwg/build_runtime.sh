#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
THIRD_PARTY_ROOT="$PROJECT_ROOT/third_party/libredwg"
LOCK_FILE="$THIRD_PARTY_ROOT/UPSTREAM.lock.json"
RUNTIME_DIR="$PROJECT_ROOT/.runtime/libredwg"
INSTALL_DIR="$RUNTIME_DIR/install"
MANIFEST_PATH="$RUNTIME_DIR/runtime-manifest.json"
BUILD_LOG_PATH="$RUNTIME_DIR/build.log"

fail() {
  printf '%s\n' "$1" >&2
  exit 2
}

fail_with_log() {
  cp "$BUILD_LOG" "$BUILD_LOG_PATH"
  tail -n 80 "$BUILD_LOG_PATH" >&2
  fail "$1; full log: $BUILD_LOG_PATH"
}

for command_name in tar autoreconf make python3 file; do
  command -v "$command_name" >/dev/null 2>&1 \
    || fail "required build command is missing: $command_name"
done

[ -f "$LOCK_FILE" ] || fail "upstream lock is missing: $LOCK_FILE"
mkdir -p "$RUNTIME_DIR"

IFS=$'\t' read -r VERSION COMMIT JSMN_COMMIT LIBREDWG_REL LIBREDWG_SHA JSMN_REL JSMN_SHA < <(
  python3 - "$LOCK_FILE" <<'PY'
import json
import pathlib
import sys

lock_path = pathlib.Path(sys.argv[1])
lock = json.loads(lock_path.read_text(encoding="utf-8"))
archives = lock.get("source_archives")
if not isinstance(archives, dict):
    raise SystemExit("source_archives is missing from the upstream lock")
values = [
    lock.get("version"),
    lock.get("commit"),
    lock.get("jsmn_commit"),
    (archives.get("libredwg") or {}).get("path"),
    (archives.get("libredwg") or {}).get("sha256"),
    (archives.get("jsmn") or {}).get("path"),
    (archives.get("jsmn") or {}).get("sha256"),
]
if any(not isinstance(value, str) or not value for value in values):
    raise SystemExit("upstream lock has incomplete source metadata")
for relative in (values[3], values[5]):
    path = pathlib.PurePosixPath(relative)
    if path.is_absolute() or ".." in path.parts:
        raise SystemExit(f"unsafe archive path in upstream lock: {relative}")
print("\t".join(values))
PY
)

LIBREDWG_ARCHIVE="$THIRD_PARTY_ROOT/$LIBREDWG_REL"
JSMN_ARCHIVE="$THIRD_PARTY_ROOT/$JSMN_REL"
[ -f "$LIBREDWG_ARCHIVE" ] || fail "LibreDWG source archive is missing: $LIBREDWG_ARCHIVE"
[ -f "$JSMN_ARCHIVE" ] || fail "jsmn source archive is missing: $JSMN_ARCHIVE"

python3 - "$LIBREDWG_ARCHIVE" "$LIBREDWG_SHA" "$JSMN_ARCHIVE" "$JSMN_SHA" <<'PY'
import hashlib
import pathlib
import sys
import tarfile

for archive_value, expected in zip(sys.argv[1::2], sys.argv[2::2]):
    archive = pathlib.Path(archive_value)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    if digest != expected:
        raise SystemExit(
            f"source archive hash mismatch for {archive}: expected {expected}, got {digest}"
        )
    with tarfile.open(archive, "r:gz") as stream:
        for member in stream.getmembers():
            path = pathlib.PurePosixPath(member.name)
            if path.is_absolute() or ".." in path.parts:
                raise SystemExit(f"unsafe path in source archive {archive}: {member.name}")
PY

STAGE_DIR="$(mktemp -d "$RUNTIME_DIR/.build.XXXXXX")"
SOURCE_DIR="$STAGE_DIR/source"
BUILD_DIR="$STAGE_DIR/build"
BUILD_LOG="$STAGE_DIR/build.log"
PREVIOUS_INSTALL="$RUNTIME_DIR/.install.previous.$$"
MANIFEST_TMP="$RUNTIME_DIR/.runtime-manifest.$$"
INSTALL_TOUCHED=0
BUILD_SUCCEEDED=0

cleanup() {
  status=$?
  rm -rf "$STAGE_DIR"
  rm -f "$MANIFEST_TMP"
  if [ "$BUILD_SUCCEEDED" -eq 1 ]; then
    rm -rf "$PREVIOUS_INSTALL"
  elif [ "$INSTALL_TOUCHED" -eq 1 ]; then
    rm -rf "$INSTALL_DIR"
    if [ -d "$PREVIOUS_INSTALL" ]; then
      mv "$PREVIOUS_INSTALL" "$INSTALL_DIR"
    fi
  fi
  return "$status"
}
trap cleanup EXIT

mkdir -p "$SOURCE_DIR/jsmn" "$BUILD_DIR"
tar -xzf "$LIBREDWG_ARCHIVE" -C "$SOURCE_DIR"
tar -xzf "$JSMN_ARCHIVE" -C "$SOURCE_DIR/jsmn"
printf '%s\n' "$VERSION" > "$SOURCE_DIR/.tarball-version"

if ! (
  cd "$SOURCE_DIR"
  autoreconf -fvi
) >> "$BUILD_LOG" 2>&1; then
  fail_with_log "LibreDWG autoreconf failed"
fi

if ! (
  cd "$BUILD_DIR"
  "$SOURCE_DIR/configure" \
    --prefix="$INSTALL_DIR" \
    --disable-shared \
    --enable-static \
    --disable-write \
    --disable-bindings \
    --disable-python \
    --disable-docs \
    --disable-werror

  BUILD_JOBS="$(sysctl -n hw.ncpu 2>/dev/null || getconf _NPROCESSORS_ONLN 2>/dev/null || printf '2')"
  make -j "$BUILD_JOBS"
) >> "$BUILD_LOG" 2>&1; then
  fail_with_log "LibreDWG build failed"
fi

if [ -d "$INSTALL_DIR" ]; then
  mv "$INSTALL_DIR" "$PREVIOUS_INSTALL"
fi
INSTALL_TOUCHED=1
mkdir -p "$INSTALL_DIR"
if ! (
  cd "$BUILD_DIR"
  make install
) >> "$BUILD_LOG" 2>&1; then
  fail_with_log "LibreDWG install failed"
fi

DWGREAD="$INSTALL_DIR/bin/dwgread"
[ -x "$DWGREAD" ] || fail "dwgread was not installed: $DWGREAD"
VERSION_OUTPUT="$("$DWGREAD" --version 2>&1)"
case "$VERSION_OUTPUT" in
  *"$VERSION"*) ;;
  *) fail "dwgread version mismatch after build: $VERSION_OUTPUT" ;;
esac

ARCHITECTURE_FILE="$STAGE_DIR/architecture.txt"
DEPENDENCIES_FILE="$STAGE_DIR/dependencies.txt"
file "$DWGREAD" > "$ARCHITECTURE_FILE"
if command -v otool >/dev/null 2>&1; then
  otool -L "$DWGREAD" > "$DEPENDENCIES_FILE"
elif command -v ldd >/dev/null 2>&1; then
  ldd "$DWGREAD" > "$DEPENDENCIES_FILE"
else
  printf 'dynamic dependency inspection unavailable\n' > "$DEPENDENCIES_FILE"
fi
if grep -E "libredwg\.[0-9]|$STAGE_DIR|/private/var/tmp" "$DEPENDENCIES_FILE" >/dev/null 2>&1; then
  fail "dwgread has a forbidden build-time or LibreDWG dynamic dependency"
fi

python3 - "$LOCK_FILE" "$DWGREAD" "$ARCHITECTURE_FILE" "$DEPENDENCIES_FILE" "$MANIFEST_TMP" <<'PY'
import hashlib
import json
import pathlib
import sys

lock_path, binary_value, architecture_value, dependencies_value, output_value = sys.argv[1:]
lock = json.loads(pathlib.Path(lock_path).read_text(encoding="utf-8"))
binary = pathlib.Path(binary_value)
archives = lock["source_archives"]
manifest = {
    "engine": "libredwg",
    "version": lock["version"],
    "commit": lock["commit"],
    "jsmn_commit": lock["jsmn_commit"],
    "binary": "install/bin/dwgread",
    "binary_path_kind": "runtime_manifest_relative",
    "binary_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
    "libredwg_archive_sha256": archives["libredwg"]["sha256"],
    "jsmn_archive_sha256": archives["jsmn"]["sha256"],
    "architecture": pathlib.Path(architecture_value).read_text(encoding="utf-8").strip(),
    "dynamic_dependencies": pathlib.Path(dependencies_value)
    .read_text(encoding="utf-8")
    .splitlines(),
    "build_source": "pinned_source_archives",
}
pathlib.Path(output_value).write_text(
    json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
    encoding="utf-8",
)
PY
mv "$MANIFEST_TMP" "$MANIFEST_PATH"
cp "$BUILD_LOG" "$BUILD_LOG_PATH"
BUILD_SUCCEEDED=1

printf '%s\n' "$VERSION_OUTPUT"
printf 'runtime manifest: %s\n' "$MANIFEST_PATH"
