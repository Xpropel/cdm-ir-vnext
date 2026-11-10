"""从各层 manifest 提取源 DWG 修订指纹（sha256 前 16 位）。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping


def revision_key(
    facts_root: str | Path | None,
    documents_path: Path,
    cad_ir_path: Path,
) -> str:
    candidates = []
    if facts_root:
        candidates.append(Path(facts_root) / "manifest.json")
    candidates.extend(
        [
            documents_path.parent / "source" / "manifest.json",
            cad_ir_path / "manifest.json",
        ]
    )
    for path in candidates:
        if not path.is_file():
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        digest = _digest_from_manifest(payload)
        if digest:
            return digest
    return "standalone"


def _digest_from_manifest(payload: Mapping[str, Any]) -> str | None:
    source = payload.get("source") if isinstance(payload.get("source"), Mapping) else {}
    for key in ("sha256", "dwg_sha256"):
        value = source.get(key) or payload.get(key)
        if value:
            return str(value)[:16]
    artifact = str(payload.get("artifact_revision_id") or "")
    marker = "sha256:"
    if marker in artifact:
        return artifact.split(marker, 1)[1][:16]
    return None
