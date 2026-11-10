"""Plot-reachability classifier for LibreDWG OBJECTS.

Coverage denominators for DWG parsing must be plot-reachable entities.
A block definition is a library leftover when no INSERT in a content-bearing
space reaches it, transitively. Names are descriptive evidence only.

Attachment is structural, not a name match. INSERT carries ATTRIBs via
``attribs`` / ``attrib_handles`` (handle lists) or ``first_attrib`` /
``last_attrib`` (LibreDWG ends of the owned chain), and each ATTRIB
points back through ``ownerhandle``. Reachability walks that owner /
attachment chain to a content space or an INSERT-reached BLOCK_HEADER.
Never-inserted block definitions stay library.

This module is an engineering audit. It does not live in observations/.
"""

from __future__ import annotations

from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
from typing import Any, Iterable, Iterator, Mapping, Sequence

SHEET_REACHABLE = "sheet_reachable"
LIBRARY_DEFINITION = "library_definition"
MACHINERY = "machinery"
INVISIBLE_FLAGGED = "invisible_flagged"
LAYER_NO_PLOT = "layer_no_plot"
LAYER_FROZEN_OFF = "layer_frozen_off"

CATEGORIES = (
    SHEET_REACHABLE,
    LIBRARY_DEFINITION,
    MACHINERY,
    INVISIBLE_FLAGGED,
    LAYER_NO_PLOT,
    LAYER_FROZEN_OFF,
)
PLOT_REACHABLE_CATEGORIES = frozenset(
    {SHEET_REACHABLE, INVISIBLE_FLAGGED, LAYER_NO_PLOT, LAYER_FROZEN_OFF}
)

# Entity-keyed records the presenter never paints. Still machinery, not data.
ENTITY_DELIMITERS = frozenset({"BLOCK", "ENDBLK", "SEQEND"})
TABLE_TYPES = frozenset({"LAYER", "LTYPE", "STYLE"})
LAYER_FROZEN_BIT = 1
LAYER_PLOTTABLE_BIT = 16
ENTMODE_PAPER = 1
ENTMODE_MODEL = 2


@dataclass(frozen=True)
class ObjectClass:
    ordinal: int
    handle: str
    dxf: str
    category: str
    is_entity: bool
    evidence: dict[str, Any] = field(default_factory=dict)

    @property
    def object_id(self) -> str:
        return f"h:{self.handle}" if self.handle else f"o:{self.ordinal}"

    @property
    def plot_reachable(self) -> bool:
        return self.category in PLOT_REACHABLE_CATEGORIES


def classify_objects(
    objects: Iterable[Mapping[str, Any]],
    occurrences: Iterable[Mapping[str, Any]] | None = None,
) -> list[ObjectClass]:
    """Classify every OBJECTS record. One compact pass; no name-pattern rules.

    ``occurrences`` is optional CAD-IR evidence only. It never changes
    INSERT-closure reachability.
    """

    facts = [_compact_fact(ordinal, record) for ordinal, record in enumerate(objects)]
    occurrence_counts = _occurrence_counts(occurrences) if occurrences is not None else {}
    return _classify_facts(facts, occurrence_counts)


def iter_classify_objects(
    objects: Iterable[Mapping[str, Any]],
    occurrences: Iterable[Mapping[str, Any]] | None = None,
) -> Iterator[ObjectClass]:
    yield from classify_objects(objects, occurrences)


def summarize_classifications(rows: Sequence[ObjectClass]) -> dict[str, Any]:
    """Honest coverage denominators from a classified OBJECTS list."""

    by_category = Counter(row.category for row in rows)
    n_objects = len(rows)
    n_entities = sum(1 for row in rows if row.is_entity)
    n_plot_reachable = sum(1 for row in rows if row.plot_reachable)
    table_referenced = sum(
        1
        for row in rows
        if row.dxf in TABLE_TYPES and row.evidence.get("table_referenced_by_reachable")
    )
    return {
        "n_objects": n_objects,
        "n_entities": n_entities,
        "n_plot_reachable_entities": n_plot_reachable,
        "by_category": {key: int(by_category.get(key, 0)) for key in CATEGORIES},
        "n_tables_referenced_by_reachable": table_referenced,
        "n_library_definition": int(by_category.get(LIBRARY_DEFINITION, 0)),
        "n_machinery": int(by_category.get(MACHINERY, 0)),
    }


def object_handle(value: Any) -> str:
    """LibreDWG handle ``[code, size, value]`` → uppercase hex, no leading zeros."""

    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, (list, tuple)):
        return object_handle(value[-1]) if value else ""
    if isinstance(value, Mapping):
        for key in ("absolute", "value", "handle"):
            if key in value:
                return object_handle(value[key])
        return ""
    if isinstance(value, int):
        return format(value, "X") if value > 0 else ""
    text = str(value).strip().upper()
    if text.startswith("CAD:"):
        text = text[4:]
    if text.startswith("0X"):
        text = text[2:]
    try:
        number = int(text, 16)
    except ValueError:
        return ""
    return format(number, "X") if number > 0 else ""


def _compact_fact(ordinal: int, record: Mapping[str, Any]) -> dict[str, Any]:
    entity = record.get("entity")
    obj = record.get("object")
    dxf = str(entity or obj or "")
    entmode = _int_or_none(record.get("entmode"))
    return {
        "ordinal": ordinal,
        "handle": object_handle(record.get("handle")),
        "dxf": dxf,
        "is_entity": "entity" in record,
        "entmode": entmode,
        "owner": object_handle(record.get("ownerhandle") or record.get("owner")),
        "layer": object_handle(record.get("layer")),
        "ltype": object_handle(record.get("ltype")),
        "style": object_handle(record.get("style")),
        "invisible": _int_or_none(record.get("invisible")),
        "flags": _int_or_none(record.get("flags")),
        "name": str(record.get("name") or ""),
        "layout": _truthy(record.get("layout")),
        "insert_target": object_handle(record.get("block_header")) if dxf == "INSERT" else "",
        "attached": _attachment_handles(record, dxf),
        "flag0": _int_or_none(record.get("flag0")),
        "color_index": _color_index(record.get("color")),
    }


def _classify_facts(
    facts: Sequence[Mapping[str, Any]],
    occurrence_counts: Mapping[str, int],
) -> list[ObjectClass]:
    by_handle = {str(item["handle"]): item for item in facts if item["handle"]}
    space_handles = {
        str(item["handle"])
        for item in facts
        if item["dxf"] == "BLOCK_HEADER" and item["handle"] and _is_space_header(item)
    }
    model_handle = next(
        (
            str(item["handle"])
            for item in facts
            if item["dxf"] == "BLOCK_HEADER" and item["name"] == "*Model_Space" and item["handle"]
        ),
        "__model_space__",
    )
    members_by_owner: dict[str, list[str]] = defaultdict(list)
    insert_target: dict[str, str] = {}
    attached_parent: dict[str, str] = {}
    space_content: dict[str, int] = defaultdict(int)
    for item in facts:
        handle = str(item["handle"])
        owner = str(item["owner"])
        if item["is_entity"] and owner:
            members_by_owner[owner].append(handle)
        if item["dxf"] == "INSERT" and handle:
            for child in item.get("attached") or ():
                child_h = str(child)
                if child_h:
                    attached_parent.setdefault(child_h, handle)
                    if child_h not in members_by_owner[handle]:
                        members_by_owner[handle].append(child_h)
            if item["insert_target"]:
                insert_target[handle] = str(item["insert_target"])
        if item["is_entity"] and item["dxf"] not in ENTITY_DELIMITERS:
            space = _space_key(item, space_handles, model_handle)
            if space:
                space_content[space] += 1

    content_spaces = {handle for handle, count in space_content.items() if count > 0}
    seed_inserts = [
        handle
        for handle, item in ((key, by_handle.get(key)) for key in insert_target)
        if item is not None
        and _space_key(item, space_handles, model_handle) in content_spaces
    ]
    reachable_blocks = _insert_closure(seed_inserts, insert_target, members_by_owner)

    referenced_tables: set[str] = set()
    for item in facts:
        if not item["is_entity"] or item["dxf"] in ENTITY_DELIMITERS:
            continue
        if not _entity_reachable(
            item, space_handles, reachable_blocks, by_handle, model_handle, attached_parent
        ):
            continue
        for key in ("layer", "ltype", "style"):
            ref = str(item.get(key) or "")
            if ref:
                referenced_tables.add(ref)

    layers = {str(item["handle"]): item for item in facts if item["dxf"] == "LAYER" and item["handle"]}
    rows: list[ObjectClass] = []
    for item in facts:
        handle = str(item["handle"])
        evidence: dict[str, Any] = {
            "entmode": item["entmode"],
            "owner_handle": item["owner"] or None,
        }
        owner = by_handle.get(str(item["owner"]))
        if owner is not None and owner["dxf"] == "BLOCK_HEADER":
            # Name is evidence, never a classification predicate.
            evidence["owner_block_name"] = owner["name"]
        occ_key = handle or f"o:{item['ordinal']}"
        if occ_key in occurrence_counts:
            evidence["occurrence_count"] = occurrence_counts[occ_key]

        if not item["is_entity"] or item["dxf"] in ENTITY_DELIMITERS:
            if item["dxf"] in TABLE_TYPES:
                evidence["table_referenced_by_reachable"] = handle in referenced_tables
            if item["dxf"] in ENTITY_DELIMITERS:
                evidence["delimiter"] = True
            if item["dxf"] == "BLOCK_HEADER":
                evidence["block_name"] = item["name"]
                evidence["is_space"] = handle in space_handles
                evidence["insert_reachable"] = handle in reachable_blocks
            rows.append(
                ObjectClass(
                    ordinal=int(item["ordinal"]),
                    handle=handle,
                    dxf=str(item["dxf"]),
                    category=MACHINERY,
                    is_entity=bool(item["is_entity"]),
                    evidence=evidence,
                )
            )
            continue

        reachable = _entity_reachable(
            item, space_handles, reachable_blocks, by_handle, model_handle, attached_parent
        )
        evidence["insert_reachable_block"] = str(item["owner"]) in reachable_blocks
        evidence["in_content_space"] = (
            _space_key(item, space_handles, model_handle) in content_spaces
        )
        if not reachable:
            rows.append(
                ObjectClass(
                    ordinal=int(item["ordinal"]),
                    handle=handle,
                    dxf=str(item["dxf"]),
                    category=LIBRARY_DEFINITION,
                    is_entity=True,
                    evidence=evidence,
                )
            )
            continue

        suppressed = _plot_suppression(item, layers)
        if suppressed is not None:
            category, extra = suppressed
            evidence.update(extra)
            rows.append(
                ObjectClass(
                    ordinal=int(item["ordinal"]),
                    handle=handle,
                    dxf=str(item["dxf"]),
                    category=category,
                    is_entity=True,
                    evidence=evidence,
                )
            )
            continue

        rows.append(
            ObjectClass(
                ordinal=int(item["ordinal"]),
                handle=handle,
                dxf=str(item["dxf"]),
                category=SHEET_REACHABLE,
                is_entity=True,
                evidence=evidence,
            )
        )
    return rows


def _insert_closure(
    seed_inserts: Sequence[str],
    insert_target: Mapping[str, str],
    members_by_owner: Mapping[str, Sequence[str]],
) -> set[str]:
    reachable: set[str] = set()
    queue: deque[str] = deque()
    for handle in seed_inserts:
        target = insert_target.get(handle)
        if target and target not in reachable:
            reachable.add(target)
            queue.append(target)
    while queue:
        block = queue.popleft()
        for member in members_by_owner.get(block, ()):
            nested = insert_target.get(member)
            if nested and nested not in reachable:
                reachable.add(nested)
                queue.append(nested)
    return reachable


def _is_space_header(item: Mapping[str, Any]) -> bool:
    """Layout blocks are spaces. Reserved *Model_Space / *Paper_Space* names
    are AutoCAD layout identifiers, not project encoding."""

    if item.get("layout"):
        return True
    name = str(item.get("name") or "")
    return name == "*Model_Space" or name.startswith("*Paper_Space")


def _space_key(
    item: Mapping[str, Any],
    space_handles: set[str],
    model_handle: str,
) -> str:
    """Which layout space owns this entity. Empty string = a block definition."""

    owner = str(item.get("owner") or "")
    if owner in space_handles:
        return owner
    entmode = item.get("entmode")
    if entmode == ENTMODE_MODEL:
        return model_handle
    if entmode == ENTMODE_PAPER:
        return owner or "__paper_space__"
    return ""


def _entity_reachable(
    item: Mapping[str, Any],
    space_handles: set[str],
    reachable_blocks: set[str],
    by_handle: Mapping[str, Mapping[str, Any]],
    model_handle: str,
    attached_parent: Mapping[str, str] | None = None,
) -> bool:
    """True if this record sits in a content space or a reached block.

    ATTRIB (and VERTEX) are owned by the INSERT/POLYLINE, not by the
    BLOCK_HEADER. Walk ``ownerhandle`` / ``owner``, and if that is empty
    the INSERT attachment map built from ``attribs`` / ``attrib_handles``
    / ``first_attrib`` / ``last_attrib``. Do not stop at one hop.
    """

    parents = attached_parent or {}
    current: Mapping[str, Any] | None = item
    seen: set[str] = set()
    while current is not None:
        handle = str(current.get("handle") or "")
        if handle:
            if handle in seen:
                return False
            seen.add(handle)
        if _space_key(current, space_handles, model_handle):
            return True
        owner = str(current.get("owner") or "") or str(parents.get(handle) or "")
        if owner in space_handles or owner in reachable_blocks:
            return True
        header = by_handle.get(owner)
        if header is None:
            return False
        if _is_space_header(header):
            return True
        current = header
    return False


def _plot_suppression(
    item: Mapping[str, Any],
    layers: Mapping[str, Mapping[str, Any]],
) -> tuple[str, dict[str, Any]] | None:
    if _entity_invisible(item):
        return INVISIBLE_FLAGGED, {"invisible": item.get("invisible"), "flags": item.get("flags")}
    layer = layers.get(str(item.get("layer") or ""), {})
    name = str(layer.get("name") or "")
    flag0 = _int_or_none(layer.get("flag0"))
    color_index = _int_or_none(layer.get("color_index"))
    extra = {"layer_handle": item.get("layer") or None, "layer_name": name or None, "layer_flag0": flag0}
    if _layer_name_is_defpoints(name):
        extra["suppression"] = "defpoints"
        return LAYER_NO_PLOT, extra
    if flag0 is not None and flag0 & LAYER_FROZEN_BIT:
        extra["suppression"] = "frozen"
        return LAYER_FROZEN_OFF, extra
    if color_index is not None and color_index < 0:
        extra["suppression"] = "layer_off"
        extra["layer_color_index"] = color_index
        return LAYER_FROZEN_OFF, extra
    if flag0 is not None and (flag0 & LAYER_PLOTTABLE_BIT) == 0:
        extra["suppression"] = "not_plottable"
        return LAYER_NO_PLOT, extra
    return None


def _entity_invisible(item: Mapping[str, Any]) -> bool:
    invisible = _int_or_none(item.get("invisible"))
    if invisible is not None and invisible & 1:
        return True
    if item.get("dxf") in {"ATTRIB", "ATTDEF"}:
        flags = _int_or_none(item.get("flags"))
        if flags is not None and flags & 1:
            return True
    return False


def _layer_name_is_defpoints(layer: str) -> bool:
    """AutoCAD reserved non-plot layer. Leaf after ``$`` xref qualifier."""

    token = str(layer or "").strip()
    if not token:
        return False
    return token.rsplit("$", 1)[-1].upper() == "DEFPOINTS"


def _occurrence_counts(occurrences: Iterable[Mapping[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = defaultdict(int)
    for row in occurrences:
        handle = object_handle(row.get("handle") or row.get("source_handle"))
        if handle:
            counts[handle] += 1
            continue
        ref = str(row.get("object") or "")
        if ref.startswith("cad:"):
            handle = object_handle(ref[4:])
            if handle:
                counts[handle] += 1
    return dict(counts)


def _int_or_none(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return int(value) if isinstance(value, bool) else None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _truthy(value: Any) -> bool:
    return value in (True, 1, "1")


def _color_index(value: Any) -> int | None:
    if isinstance(value, Mapping):
        return _int_or_none(value.get("index"))
    return _int_or_none(value)


def _attachment_handles(record: Mapping[str, Any], dxf: str) -> tuple[str, ...]:
    """INSERT → ATTRIB handles. Field names differ across LibreDWG dumps."""

    if dxf != "INSERT":
        return ()
    found: list[str] = []
    seen: set[str] = set()
    for key in ("attribs", "attrib_handles", "first_attrib", "last_attrib"):
        if key not in record:
            continue
        for handle in _iter_handle_values(record.get(key)):
            if handle and handle not in seen:
                seen.add(handle)
                found.append(handle)
    return tuple(found)


def _iter_handle_values(value: Any) -> Iterator[str]:
    if value is None or isinstance(value, bool):
        return
    if isinstance(value, Mapping):
        handle = object_handle(value.get("handle") if "handle" in value else value)
        if handle:
            yield handle
        return
    if isinstance(value, (list, tuple)):
        if value and all(isinstance(item, int) for item in value):
            handle = object_handle(value)
            if handle:
                yield handle
            return
        for item in value:
            yield from _iter_handle_values(item)
        return
    handle = object_handle(value)
    if handle:
        yield handle
