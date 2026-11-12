"""Card registry: runs the per-family sources and keeps the checked cards.

Each source is a module ``cdm_ir.scene3d.sources.<name>`` with ``cards(ctx) -> list[dict]``
(dict fields: ``cards.py``). ``SOURCES`` lists them in order; ``beams`` is the hook for the beam
reader (work package B): when the module does not exist the registry skips it and says so in
``Assembly.sources``. A source that raises does not stop the others; its error becomes an issue.

Components are joined only by ``component_id`` equality. Two dicts with one ID and the same
content are one card; with different content both are dropped and an issue names the ID.
"""

from __future__ import annotations

import hashlib
import importlib
import importlib.util
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

from .cards import CARD_VERSION, CardError, InstanceCard, TypeCard, card_digest, card_from_dict

logger = logging.getLogger(__name__)

SOURCES = ("columns", "slabs", "walls", "wall_columns", "raft", "beams", "footings", "sumps", "foundation_beams", "stairs", "post_pour_strips")
OPTIONAL_SOURCES = ("beams",)
SOURCE_PACKAGE = "cdm_ir.scene3d.sources"


@dataclass
class SourceRun:
    name: str
    status: str  # ``ok`` | ``missing`` | ``error``
    seconds: float = 0.0
    cards: int = 0
    rejected: int = 0
    detail: str = ""
    digest: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "status": self.status, "seconds": round(self.seconds, 3), "cards": self.cards,
                "rejected": self.rejected, "detail": self.detail, "digest": self.digest}


@dataclass
class Assembly:
    types: dict[str, TypeCard] = field(default_factory=dict)
    instances: dict[str, InstanceCard] = field(default_factory=dict)
    issues: list[dict[str, Any]] = field(default_factory=list)
    sources: list[SourceRun] = field(default_factory=list)

    def by_family(self, family: str) -> list[InstanceCard]:
        return [card for card in self.instances.values() if card.family == family]

    def to_dict(self) -> dict[str, Any]:
        return {
            "card_version": CARD_VERSION,
            "sources": [run.to_dict() for run in self.sources],
            "types": [card.to_dict() for card in self.types.values()],
            "instances": [card.to_dict() for card in self.instances.values()],
            "issues": list(self.issues),
        }


def source_digest(name: str) -> str:
    """Content hash of a source module file ('' when it does not exist): part of the scene's
    input hash, so a changed or newly added source (beams) rebuilds the scene."""

    spec = importlib.util.find_spec(f"{SOURCE_PACKAGE}.{name}")
    if spec is None or not spec.origin:
        return ""
    try:
        return hashlib.sha256(Path(spec.origin).read_bytes()).hexdigest()[:16]
    except OSError:
        return ""


def load_source(name: str) -> Callable[[Any], Sequence[dict[str, Any]]] | None:
    if importlib.util.find_spec(f"{SOURCE_PACKAGE}.{name}") is None:
        return None
    module = importlib.import_module(f"{SOURCE_PACKAGE}.{name}")
    entry = getattr(module, "cards", None)
    if not callable(entry):
        raise CardError("cards", f"{SOURCE_PACKAGE}.{name} has no cards(ctx)")
    return entry


def collect(
    ctx: Any,
    *,
    sources: Iterable[str] = SOURCES,
    entries: dict[str, Callable[[Any], Sequence[dict[str, Any]]]] | None = None,
) -> Assembly:
    """Run the sources on ``ctx``. ``entries`` maps a source name to a callable used instead of
    the module (tests)."""

    assembly = Assembly()
    seen: dict[str, tuple[str, str]] = {}
    dropped: set[str] = set()
    for name in sources:
        run = SourceRun(name, "ok", digest=source_digest(name))
        began = time.monotonic()
        try:
            entry = (entries or {}).get(name) or load_source(name)
            if entry is None:
                run.status = "missing"
                run.detail = "no module; skipped" if name in OPTIONAL_SOURCES else "no module"
                assembly.sources.append(run)
                continue
            raw_cards = list(entry(ctx) or ())
        except Exception as exc:  # noqa: BLE001 - one broken source must not take the scene down
            logger.exception("scene3d source %s failed", name)
            run.status = "error"
            run.detail = f"{type(exc).__name__}: {exc}"[:500]
            run.seconds = time.monotonic() - began
            assembly.sources.append(run)
            assembly.issues.append({"code": "source_failed", "detail": run.detail, "source": name})
            continue
        for raw in raw_cards:
            try:
                card = card_from_dict(raw)
            except CardError as exc:
                run.rejected += 1
                assembly.issues.append({"code": "card_rejected", "detail": str(exc), "source": name,
                                        "card": _card_label(raw)})
                continue
            key = card.type_id if isinstance(card, TypeCard) else card.component_id
            kind = "type" if isinstance(card, TypeCard) else "instance"
            content = card_digest(card)
            previous = seen.get(f"{kind}:{key}")
            if previous is not None:
                if previous[1] != content and key not in dropped:
                    dropped.add(key)
                    assembly.issues.append({"code": "duplicate_id_conflict", "detail": f"{kind} {key} from {previous[0]} and {name} differ; both left out", "id": key})
                continue
            seen[f"{kind}:{key}"] = (name, content)
            if isinstance(card, TypeCard):
                assembly.types[key] = card
            else:
                assembly.instances[key] = card
            run.cards += 1
        run.seconds = time.monotonic() - began
        assembly.sources.append(run)
    for key in dropped:
        assembly.instances.pop(key, None)
        assembly.types.pop(key, None)
    assembly.issues.extend(getattr(ctx, "issues", ()))
    return assembly


def _card_label(raw: Any) -> str:
    if isinstance(raw, dict):
        return str(raw.get("component_id") or raw.get("type_id") or raw.get("mark") or "?")
    return "?"
