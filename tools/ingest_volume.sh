#!/bin/bash
# After LibreDWG + CAD-IR exist, stub ObjectARX and run L0–L3 one unit at a time.
# Usage: ingest_volume.sh <stem> <discipline> <dwg> [project]
# Env (all optional): CDM_IR_LIBREDWG_ROOT, CDM_IR_OBJECTARX_ROOT,
# CDM_IR_BUILDING_NAME, PYTHON
set -euo pipefail
PYTHON="${PYTHON:-python}"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
COMPILER="$(cd "$SCRIPT_DIR/.." && pwd)"
RESULT="${CDM_IR_LIBREDWG_ROOT:-$COMPILER/.parse/result-libre}"
ARX_ROOT="${CDM_IR_OBJECTARX_ROOT:-$COMPILER/.parse/result-objectarx}"
STEM="${1:?output stem}"
DISCIPLINE="${2:?discipline id}"
DWG="${3:?dwg path}"
PROJECT="${4:-$STEM}"
BUILDING_NAME="${CDM_IR_BUILDING_NAME:-$STEM}"
EXPORT="$RESULT/$STEM"
IR="${CDM_IR_CAD_IR_ROOT:-$RESULT/${STEM}-cad-ir}"
ARX="$ARX_ROOT/$STEM"
if [ ! -f "$EXPORT/export_state.json" ] || [ ! -f "$IR/manifest.json" ]; then
  echo "missing parse/IR for $STEM" >&2
  exit 1
fi
"$PYTHON" "$COMPILER/tools/stub_objectarx.py" --libre-root "$EXPORT" --output "$ARX"
cd "$COMPILER"
for unit in \
  L0_artifacts \
  L1_libredwg_facts \
  L2_document_graph \
  L2_sheet_packages \
  title_block_extractor \
  reading_knowledge \
  L2_evidence_index \
  axis_extractor \
  L3_L4_spatial_observations
do
  echo "==== UNIT $unit ===="
  "$PYTHON" -m cdm_ir run \
    --project "$PROJECT" \
    --dwg "$DWG" \
    --libredwg-root "$EXPORT" \
    --libredwg-cad-ir-root "$IR" \
    --objectarx-root "$ARX" \
    --discipline "$DISCIPLINE" \
    --building-name "$BUILDING_NAME" \
    --without-llm \
    --no-incremental \
    --only "$unit"
done
