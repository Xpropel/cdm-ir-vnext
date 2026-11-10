"""Deterministic structural scope parsing and evidence-bound scope binding.

This module turns *verbatim* drawing text into one common scope shape used by
the structure specialist extractors.  It deliberately does not infer a floor
from a sheet title, pick a nearby grid, or treat an absent scope as project
wide.  A surrounding scope may supplement a rule only when the caller gives
an explicit relation (``applies_to_refs``) or the two records share a stable
section/table/row/group address.

The public functions accept ordinary mappings so they can be used before the
central extractor catalog is wired:

``parse_structural_scope(text)``
    Parse storey, elevation, axis and project-zone phrases from one source
    string without consulting project state.

``bind_structural_scopes(records, ...)``
    Enrich rules/properties with parsed scopes and resolve their labels against
    optional vertical-system, axis and project-zone catalogs.

``bind_scope(record, ...)``
    Convenience wrapper returning the single binding record.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from .contracts import make_coverage, make_scope


EXTRACTOR_ID = "structure_scope_binding"
MANIFEST = {
    "id": EXTRACTOR_ID,
    "title": "结构统一作用域绑定器",
    "discipline": "structure",
    "grammar_layer": "discipline_notation",
    "depends_on": ("vertical_system", "axis_extractor"),
    "consumes": ("structure_general_rules", "vertical_system", "axis_extractor"),
    "emits": "scope_binding",
    "emits_artifact": "structure_scope_bindings",
    "code_paths": (
        "cdm_ir/disciplines/structure/extractors/scope_binding.py",
    ),
    "overlay": None,
    "in_default_pipeline": False,
    "frozen_if_discipline": (),
    "status": "available",
    "entry": "bind_structural_scopes",
}

_STOREY_TOKEN = (
    r"地下(?:[一二三四五六七八九十百]+|\d+)层|"
    r"(?:负|第)?(?:[一二三四五六七八九十百]+|\d+)层|"
    r"首层|底层|顶层|屋面层?|屋顶|夹层"
)
_STOREY_RANGE_RE = re.compile(
    rf"(?P<start>{_STOREY_TOKEN})\s*(?:[~～—－]|至|到)\s*"
    rf"(?P<end>{_STOREY_TOKEN})"
)
_STOREY_NUMERIC_RANGE_RE = re.compile(
    r"(?P<start>\d+)\s*(?:[~～—－]|至|到)\s*(?P<end>\d+)\s*层"
)
_STOREY_RE = re.compile(_STOREY_TOKEN)

_NUMBER = r"[±+＋\-−]?\d+(?:\.\d+)?"
_M_UNIT = r"(?:m(?!m)|米)"
_ELEVATION_RANGE_RE = re.compile(
    rf"(?P<raw>(?:标高\s*)?(?P<start>{_NUMBER})\s*(?:{_M_UNIT})?\s*"
    rf"(?:[~～—－]|至|到)\s*(?:标高\s*)?(?P<end>{_NUMBER})\s*(?:{_M_UNIT})?)",
    re.IGNORECASE,
)
_DATUM_TO_ELEVATION_RE = re.compile(
    rf"(?P<raw>(?P<datum>基础(?:顶面?|底面?)|筏板(?:顶面?|底面?)|"
    rf"桩顶|承台顶|地下室底板(?:顶面?)?|±\s*0(?:\.0+)?)\s*"
    rf"(?:[~～—－]|至|到)\s*(?:标高\s*)?(?P<end>{_NUMBER})"
    rf"\s*(?:{_M_UNIT})?\s*(?P<inclusive>[（(]含[）)])?)"
)
_ELEVATION_BOUND_RE = re.compile(
    rf"(?P<raw>(?:标高\s*)?(?P<value>{_NUMBER})\s*(?:{_M_UNIT})?\s*"
    rf"(?P<direction>以上|以下|及以上|及以下|不低于|不高于)"
    rf"\s*(?P<inclusive>[（(]含[）)])?)"
)

_AXIS_LABEL = r"(?:\d+(?:/\d+)?|[A-Za-z](?:/\d+)?)"
_AXIS_RANGE_RE = re.compile(
    rf"(?P<raw>(?P<start>{_AXIS_LABEL})\s*"
    rf"(?:[~～—－-]|至|到)\s*(?P<end>{_AXIS_LABEL})\s*轴)",
    re.IGNORECASE,
)
_SINGLE_AXIS_RE = re.compile(rf"(?<![A-Za-z0-9/])(?P<label>{_AXIS_LABEL})\s*轴", re.IGNORECASE)

_GLOBAL_SCOPE_RE = re.compile(r"本工程|所有(?:构件|楼层|区域)?|全部(?:构件|楼层|区域)?|各层")
_PROJECT_ZONE_RE = re.compile(
    r"主楼|裙房|塔楼|地下室|水池|厂房|厂廊|楼梯间|电梯间|机房|"
    r"基坑|屋面|(?:[A-Za-z0-9\u4e00-\u9fff]{1,10})(?:分区|区段)"
)
_ZONE_FALSE_POSITIVES = {
    "加密区",
    "非加密区",
    "支座区",
    "节点区",
    "连接区",
    "连接区段",
    "搭接区",
}

_MEMBER_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("basement_wall", re.compile(r"地下室外墙")),
    ("column", re.compile(r"框架柱|构造柱|暗柱|柱")),
    ("beam", re.compile(r"框架梁|连梁|基础梁|梁")),
    ("slab", re.compile(r"楼板|屋面板|底板|顶板|板")),
    ("wall", re.compile(r"剪力墙|挡土墙|墙")),
    ("foundation", re.compile(r"筏板基础|独立基础|联合基础|条形基础|基础")),
    ("stair", re.compile(r"楼梯|梯板|梯梁|平台板")),
    ("pile_cap", re.compile(r"承台")),
    ("pile", re.compile(r"桩")),
    ("reinforcement", re.compile(r"钢筋|纵筋|箍筋")),
    ("concrete", re.compile(r"混凝土")),
)

_CONTEXT_KEYS = (
    "group_ref",
    "section_ref",
    "table_ref",
    "row_ref",
    "region_ref",
)


def parse_structural_scope(
    text: str,
    *,
    member_kinds: Sequence[str] = (),
    project_zone_catalog: Sequence[Any] = (),
) -> dict[str, Any]:
    """Parse an explicit structural scope while retaining every raw phrase.

    Numeric ranges are accepted as elevation ranges only when the phrase has
    elevation context (``标高``/datum/``m``) or decimal precision typical of a
    drawing elevation.  This prevents bar diameters and percentages from being
    misclassified as vertical ranges.
    """

    source_text = str(text or "")
    scope = make_scope()
    scope.update(
        {
            "global_project": bool(_GLOBAL_SCOPE_RE.search(source_text)),
            "project_zones": [],
            "storeys": [],
            "elevation_ranges": [],
            "axis_ranges": [],
            "member_kinds": _unique((*member_kinds, *_member_kinds(source_text))),
            "raw_fragments": [],
            "resolution": {
                "storey_refs": [],
                "axis_refs": [],
                "project_zone_refs": [],
            },
            "unresolved": [],
        }
    )

    occupied_storeys: list[tuple[int, int]] = []
    for match in _STOREY_RANGE_RE.finditer(source_text):
        occupied_storeys.append(match.span())
        scope["storeys"].append(
            {
                "raw": match.group(0),
                "start": _normalise_storey(match.group("start")),
                "end": _normalise_storey(match.group("end")),
                "kind": "range",
            }
        )
    for match in _STOREY_NUMERIC_RANGE_RE.finditer(source_text):
        occupied_storeys.append(match.span())
        scope["storeys"].append(
            {
                "raw": match.group(0),
                "start": f"{match.group('start')}层",
                "end": f"{match.group('end')}层",
                "kind": "range",
            }
        )
    for match in _STOREY_RE.finditer(source_text):
        if _inside_any(match.span(), occupied_storeys):
            continue
        scope["storeys"].append(
            {
                "raw": match.group(0),
                "start": _normalise_storey(match.group(0)),
                "end": _normalise_storey(match.group(0)),
                "kind": "single",
            }
        )

    occupied_elevations: list[tuple[int, int]] = []
    for match in _DATUM_TO_ELEVATION_RE.finditer(source_text):
        occupied_elevations.append(match.span())
        scope["elevation_ranges"].append(
            {
                "raw": match.group("raw"),
                "lower": {
                    "datum": _compact(match.group("datum")),
                    "value_m": None,
                    "inclusive": True,
                },
                "upper": {
                    "datum": "relative_project_datum",
                    "value_m": _number(match.group("end")),
                    "inclusive": bool(match.group("inclusive")),
                },
                "unit": "m",
            }
        )
    for match in _ELEVATION_RANGE_RE.finditer(source_text):
        if _inside_any(match.span(), occupied_elevations):
            continue
        raw = match.group("raw")
        if not _looks_like_elevation_range(source_text, match.span(), raw):
            continue
        occupied_elevations.append(match.span())
        scope["elevation_ranges"].append(
            {
                "raw": raw,
                "lower": {
                    "datum": "relative_project_datum",
                    "value_m": _number(match.group("start")),
                    "inclusive": True,
                },
                "upper": {
                    "datum": "relative_project_datum",
                    "value_m": _number(match.group("end")),
                    "inclusive": True,
                },
                "unit": "m",
            }
        )
    for match in _ELEVATION_BOUND_RE.finditer(source_text):
        if _inside_any(match.span(), occupied_elevations):
            continue
        direction = match.group("direction")
        value = _number(match.group("value"))
        inclusive = direction in {"及以上", "及以下", "不低于", "不高于"} or bool(
            match.group("inclusive")
        )
        bound = {
            "datum": "relative_project_datum",
            "value_m": value,
            "inclusive": inclusive,
        }
        scope["elevation_ranges"].append(
            {
                "raw": match.group("raw"),
                "lower": bound if "以上" in direction or direction == "不低于" else None,
                "upper": bound if "以下" in direction or direction == "不高于" else None,
                "unit": "m",
            }
        )

    occupied_axes: list[tuple[int, int]] = []
    for match in _AXIS_RANGE_RE.finditer(source_text):
        occupied_axes.append(match.span())
        scope["axis_ranges"].append(
            {
                "raw": match.group("raw"),
                "start": match.group("start").upper(),
                "end": match.group("end").upper(),
                "kind": "range",
            }
        )
    for match in _SINGLE_AXIS_RE.finditer(source_text):
        if _inside_any(match.span(), occupied_axes):
            continue
        label = match.group("label").upper()
        scope["axis_ranges"].append(
            {"raw": match.group(0), "start": label, "end": label, "kind": "single"}
        )

    catalog_names = _catalog_names(project_zone_catalog)
    zone_terms = [match.group(0) for match in _PROJECT_ZONE_RE.finditer(source_text)]
    zone_terms.extend(name for name in catalog_names if name and name in source_text)
    for term in _unique(zone_terms):
        if term in _ZONE_FALSE_POSITIVES:
            continue
        scope["project_zones"].append({"raw": term, "name": term})

    fragments = []
    fragments.extend(item["raw"] for item in scope["project_zones"])
    fragments.extend(item["raw"] for item in scope["storeys"])
    fragments.extend(item["raw"] for item in scope["elevation_ranges"])
    fragments.extend(item["raw"] for item in scope["axis_ranges"])
    if scope["global_project"]:
        fragments.extend(match.group(0) for match in _GLOBAL_SCOPE_RE.finditer(source_text))
    scope["raw_fragments"] = _unique(fragments)

    if len(scope["project_zones"]) == 1:
        scope["project_zone"] = scope["project_zones"][0]["name"]
    if len(scope["storeys"]) == 1:
        item = scope["storeys"][0]
        scope["storey"] = item["start"] if item["kind"] == "single" else item["raw"]
    if len(scope["elevation_ranges"]) == 1:
        scope["elevation"] = dict(scope["elevation_ranges"][0])
    scope["axis_refs"] = _unique(
        value
        for item in scope["axis_ranges"]
        for value in (item["start"], item["end"])
    )
    scope["status"] = "explicit" if _has_semantic_scope(scope) else "unresolved"
    if scope["status"] == "unresolved":
        scope["unresolved"].append("no_explicit_structural_scope")
    return scope


def bind_structural_scopes(
    records: Sequence[Mapping[str, Any]] | Mapping[str, Any],
    *,
    scope_contexts: Sequence[Mapping[str, Any]] = (),
    vertical_system: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None = None,
    axis_catalog: Mapping[str, Any] | Sequence[Any] | None = None,
    project_zone_catalog: Sequence[Any] = (),
    default_scope: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Bind every record to a unified, source-addressable structural scope."""

    rows = _record_sequence(records)
    bindings = [
        _bind_one(
            record,
            scope_contexts=scope_contexts,
            vertical_system=vertical_system,
            axis_catalog=axis_catalog,
            project_zone_catalog=project_zone_catalog,
            default_scope=default_scope,
        )
        for record in rows
    ]
    unresolved_count = sum(1 for item in bindings if item["unresolved"])
    source_refs = _unique(
        ref
        for item in bindings
        for ref in (item.get("source") or {}).get("source_refs") or ()
    )
    status = (
        "unparsed"
        if not bindings
        else ("partial" if unresolved_count else "complete")
    )
    return {
        "schema_version": "structure-scope-binding/1.0.0",
        "extractor_id": EXTRACTOR_ID,
        "status": status,
        "binding_count": len(bindings),
        "unresolved_count": unresolved_count,
        "bindings": bindings,
        "coverage": make_coverage(
            EXTRACTOR_ID,
            status=status,
            parameter_families=("storey", "elevation", "axis", "project_zone"),
            candidate_count=len(bindings),
            unresolved_count=unresolved_count,
            evidence_refs=source_refs,
        ),
    }


def bind_scope(record: Mapping[str, Any], **kwargs: Any) -> dict[str, Any]:
    """Return one binding record; useful to specialist extractors."""

    result = bind_structural_scopes([record], **kwargs)
    return result["bindings"][0]


def bind_scope_to_rules(
    rules: Sequence[Mapping[str, Any]] | Mapping[str, Any], **kwargs: Any
) -> dict[str, Any]:
    """Compatibility alias expressing the most common caller intent."""

    return bind_structural_scopes(rules, **kwargs)


def _bind_one(
    record: Mapping[str, Any],
    *,
    scope_contexts: Sequence[Mapping[str, Any]],
    vertical_system: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None,
    axis_catalog: Mapping[str, Any] | Sequence[Any] | None,
    project_zone_catalog: Sequence[Any],
    default_scope: Mapping[str, Any] | None,
) -> dict[str, Any]:
    raw_text = _record_text(record)
    subject = record.get("subject") if isinstance(record.get("subject"), Mapping) else {}
    member_kinds = _subject_member_kinds(subject, record.get("scope"))
    parsed = parse_structural_scope(
        raw_text,
        member_kinds=member_kinds,
        project_zone_catalog=project_zone_catalog,
    )
    origins = ["explicit_rule_text"] if parsed["status"] == "explicit" else []

    inherited_contexts = [
        context for context in scope_contexts if _contexts_are_explicitly_related(record, context)
    ]
    inherited_scope_sources: list[dict[str, Any]] = []
    for context in inherited_contexts:
        context_scope = parse_structural_scope(
            _record_text(context), project_zone_catalog=project_zone_catalog
        )
        if context_scope["status"] != "explicit":
            continue
        parsed = _fill_missing_scope_dimensions(parsed, context_scope)
        origins.append("explicit_related_context")
        inherited_scope_sources.append(_record_source(context))

    if default_scope:
        # Transport/document addresses may be inherited.  Semantic ranges are
        # never copied from an unqualified default.
        parsed["document_scope"] = {
            key: value
            for key, value in default_scope.items()
            if key in {"project_ref", "drawing_ref", "sheet_ref", "region_ref"}
            and value not in (None, "")
        }

    unresolved = list(parsed.get("unresolved") or ())
    if parsed.get("status") == "explicit" and "no_explicit_structural_scope" in unresolved:
        unresolved.remove("no_explicit_structural_scope")
    _resolve_storeys(parsed, vertical_system, unresolved)
    _resolve_axes(parsed, axis_catalog, unresolved)
    _resolve_project_zones(parsed, project_zone_catalog, unresolved)

    confidence = 0.97 if origins == ["explicit_rule_text"] else (0.84 if origins else 0.0)
    if unresolved and confidence:
        confidence = max(0.5, confidence - 0.08)
    source = _record_source(record)
    return {
        "binding_id": str(record.get("candidate_id") or record.get("rule_id") or ""),
        "scope": parsed,
        "scope_origin": origins,
        "raw_text": raw_text,
        "source": source,
        "scope_sources": [source, *inherited_scope_sources],
        "confidence": confidence,
        "unresolved": _unique(unresolved),
    }


def _resolve_storeys(
    scope: dict[str, Any],
    vertical_system: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None,
    unresolved: list[str],
) -> None:
    catalog = _storey_catalog(vertical_system)
    order = _storey_order(vertical_system)
    if not scope["storeys"] or not catalog:
        return
    refs: list[str] = []
    for item in scope["storeys"]:
        endpoints: list[str] = []
        for field in ("start", "end"):
            token = _compact(item.get(field))
            matches = catalog.get(token, ())
            if len(matches) == 1:
                endpoints.append(matches[0])
            elif len(matches) == 0:
                unresolved.append(f"storey_not_in_catalog:{item.get(field)}")
            else:
                unresolved.append(f"storey_ambiguous_in_catalog:{item.get(field)}")
        if len(endpoints) != 2:
            continue
        if item.get("kind") == "range" and all(ref in order for ref in endpoints):
            start_index, end_index = (order.index(ref) for ref in endpoints)
            lower, upper = sorted((start_index, end_index))
            refs.extend(order[lower : upper + 1])
        else:
            refs.extend(endpoints[:1] if item.get("kind") == "single" else endpoints)
    scope["resolution"]["storey_refs"] = _unique(refs)


def _resolve_axes(
    scope: dict[str, Any],
    axis_catalog: Mapping[str, Any] | Sequence[Any] | None,
    unresolved: list[str],
) -> None:
    order = _axis_order(axis_catalog)
    labels = set(order)
    if not scope["axis_ranges"] or not labels:
        return
    resolved: list[str] = []
    for item in scope["axis_ranges"]:
        start = item["start"].upper()
        end = item["end"].upper()
        for label in (start, end):
            if label not in labels:
                unresolved.append(f"axis_not_in_catalog:{label}")
        if start not in labels or end not in labels:
            continue
        if item.get("kind") == "range":
            start_index, end_index = order.index(start), order.index(end)
            lower, upper = sorted((start_index, end_index))
            resolved.extend(order[lower : upper + 1])
        else:
            resolved.append(start)
    scope["resolution"]["axis_refs"] = _unique(resolved)


def _resolve_project_zones(
    scope: dict[str, Any], catalog_values: Sequence[Any], unresolved: list[str]
) -> None:
    catalog = _project_zone_catalog(catalog_values)
    if not scope["project_zones"] or not catalog:
        return
    resolved: list[str] = []
    for item in scope["project_zones"]:
        name = _compact(item["name"])
        if name in catalog:
            resolved.append(str(catalog[name]))
        else:
            unresolved.append(f"project_zone_not_in_catalog:{item['name']}")
    scope["resolution"]["project_zone_refs"] = _unique(resolved)


def _fill_missing_scope_dimensions(
    explicit: dict[str, Any], context: Mapping[str, Any]
) -> dict[str, Any]:
    result = dict(explicit)
    for key in ("project_zones", "storeys", "elevation_ranges", "axis_ranges"):
        if not result.get(key) and context.get(key):
            result[key] = [dict(item) for item in context[key]]
    if not result.get("global_project") and context.get("global_project"):
        result["global_project"] = True
    result["member_kinds"] = _unique(
        (*(result.get("member_kinds") or ()), *(context.get("member_kinds") or ()))
    )
    result["raw_fragments"] = _unique(
        (*(result.get("raw_fragments") or ()), *(context.get("raw_fragments") or ()))
    )
    if _has_semantic_scope(result):
        result["status"] = "explicit"
        result["unresolved"] = [
            item
            for item in result.get("unresolved") or ()
            if item != "no_explicit_structural_scope"
        ]
    return result


def _has_semantic_scope(scope: Mapping[str, Any]) -> bool:
    return bool(
        scope.get("global_project")
        or scope.get("project_zones")
        or scope.get("storeys")
        or scope.get("elevation_ranges")
        or scope.get("axis_ranges")
        or scope.get("member_kinds")
    )


def _contexts_are_explicitly_related(
    record: Mapping[str, Any], context: Mapping[str, Any]
) -> bool:
    record_ids = _record_ids(record)
    target_refs = {
        str(item)
        for item in context.get("applies_to_refs") or ()
        if str(item or "").strip()
    }
    if record_ids & target_refs:
        return True
    record_context = _document_context(record)
    other_context = _document_context(context)
    for key in _CONTEXT_KEYS:
        left = record_context.get(key)
        right = other_context.get(key)
        if left not in (None, "") and left == right:
            return True
    return False


def _record_ids(record: Mapping[str, Any]) -> set[str]:
    source = record.get("source") if isinstance(record.get("source"), Mapping) else {}
    return {
        str(value)
        for value in (
            record.get("candidate_id"),
            record.get("rule_id"),
            record.get("observation_id"),
            record.get("source_record_id"),
            *((source or {}).get("source_refs") or ()),
        )
        if str(value or "").strip()
    }


def _record_sequence(
    records: Sequence[Mapping[str, Any]] | Mapping[str, Any]
) -> list[Mapping[str, Any]]:
    if isinstance(records, Mapping):
        for key in ("rules", "candidates", "records"):
            value = records.get(key)
            if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
                return [item for item in value if isinstance(item, Mapping)]
        return [records]
    return [item for item in records if isinstance(item, Mapping)]


def _record_text(record: Mapping[str, Any]) -> str:
    for key in ("raw_text", "source_text", "original_text", "text", "content", "value"):
        value = record.get(key)
        if isinstance(value, Mapping):
            value = value.get("content") or value.get("text")
        if isinstance(value, str) and value.strip():
            return value.strip()
    source = record.get("source")
    if isinstance(source, Mapping) and isinstance(source.get("raw_text"), str):
        return str(source["raw_text"]).strip()
    return ""


def _record_source(record: Mapping[str, Any]) -> dict[str, Any]:
    source = record.get("source")
    if isinstance(source, Mapping):
        return dict(source)
    context = _document_context(record)
    refs = []
    for key in ("source_refs", "evidence_refs"):
        value = record.get(key)
        if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
            refs.extend(str(item) for item in value if str(item or "").strip())
    for key in ("source_record_id", "observation_id", "annotation_id", "cell_ref"):
        value = record.get(key)
        if value not in (None, ""):
            refs.append(str(value))
    return {
        "drawing_id": context.get("drawing_id") or context.get("drawing_ref"),
        "drawing_number": context.get("drawing_number") or record.get("drawing_number"),
        "drawing_title": context.get("drawing_title") or record.get("drawing_title"),
        "section": context.get("section") or record.get("section"),
        "source_refs": _unique(refs),
        "bbox": list(record.get("bbox")) if _valid_bbox(record.get("bbox")) else None,
        "handle": record.get("handle"),
        "locator": {key: value for key, value in context.items() if value not in (None, "")},
    }


def _document_context(record: Mapping[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for field in ("document_context", "context", "locator"):
        value = record.get(field)
        if isinstance(value, Mapping):
            result.update(value)
    source = record.get("source")
    if isinstance(source, Mapping) and isinstance(source.get("locator"), Mapping):
        result.update(source["locator"])
    for key in (
        "drawing_id",
        "drawing_ref",
        "drawing_number",
        "drawing_title",
        "sheet_ref",
        "section",
        "section_ref",
        "table_ref",
        "row_ref",
        "region_ref",
        "group_ref",
    ):
        if record.get(key) not in (None, ""):
            result.setdefault(key, record[key])
    return result


def _subject_member_kinds(subject: Mapping[str, Any], scope: Any) -> list[str]:
    result: list[str] = []
    object_class = str(subject.get("object_class") or "")
    if object_class and object_class not in {"structural_rule", "structural_members"}:
        result.append(object_class)
    if isinstance(scope, Mapping):
        result.extend(str(item) for item in scope.get("member_kinds") or ())
    return _unique(result)


def _member_kinds(text: str) -> list[str]:
    found: list[str] = []
    occupied: list[tuple[int, int]] = []
    for kind, pattern in _MEMBER_PATTERNS:
        for match in pattern.finditer(text):
            if kind in {"foundation", "slab"} and _member_match_is_datum(text, match.span()):
                continue
            if kind == "wall" and _inside_any(match.span(), occupied):
                continue
            found.append(kind)
            if kind in {"basement_wall", "foundation"}:
                occupied.append(match.span())
            break
    return _unique(found)


def _storey_catalog(
    value: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None,
) -> dict[str, list[str]]:
    if value is None:
        return {}
    if isinstance(value, Mapping):
        rows = value.get("storeys") or value.get("levels") or ()
    else:
        rows = value
    index: dict[str, list[str]] = {}
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        ref = str(row.get("storey_ref") or row.get("storey_id") or row.get("level_id") or "")
        if not ref:
            continue
        names = [
            row.get("name"),
            row.get("label"),
            row.get("storey_name"),
            *(row.get("aliases") or ()),
        ]
        for name in names:
            token = _compact(name)
            if token:
                index.setdefault(token, []).append(ref)
    return index


def _storey_order(
    value: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None,
) -> list[str]:
    if value is None:
        return []
    if isinstance(value, Mapping):
        rows = value.get("storeys") or value.get("levels") or ()
    else:
        rows = value
    return _unique(
        str(row.get("storey_ref") or row.get("storey_id") or row.get("level_id") or "")
        for row in rows
        if isinstance(row, Mapping)
    )


def _axis_order(value: Mapping[str, Any] | Sequence[Any] | None) -> list[str]:
    if value is None:
        return []
    if isinstance(value, Mapping):
        values: Iterable[Any] = (
            value.get("labels") or value.get("axes") or value.get("axis_labels") or ()
        )
    else:
        values = value
    labels: list[str] = []
    for item in values:
        if isinstance(item, Mapping):
            label = item.get("label") or item.get("axis_label") or item.get("name")
        else:
            label = item
        if label not in (None, ""):
            labels.append(str(label).strip().upper())
    return _unique(labels)


def _axis_labels(value: Mapping[str, Any] | Sequence[Any] | None) -> set[str]:
    """Compatibility helper retained for callers of the earlier private API."""

    return set(_axis_order(value))


def _catalog_names(values: Sequence[Any]) -> list[str]:
    names: list[str] = []
    for item in values:
        if isinstance(item, Mapping):
            value = item.get("name") or item.get("label") or item.get("project_zone")
        else:
            value = item
        if value not in (None, ""):
            names.append(str(value).strip())
    return _unique(names)


def _project_zone_catalog(values: Sequence[Any]) -> dict[str, str]:
    catalog: dict[str, str] = {}
    for item in values:
        if isinstance(item, Mapping):
            name = item.get("name") or item.get("label") or item.get("project_zone")
            ref = item.get("zone_ref") or item.get("project_zone_ref") or item.get("id") or name
        else:
            name = item
            ref = item
        if name not in (None, ""):
            catalog[_compact(name)] = str(ref)
    return catalog


def _normalise_storey(value: Any) -> str:
    token = _compact(value)
    return "一层" if token == "首层" else token


def _looks_like_elevation_range(text: str, span: tuple[int, int], raw: str) -> bool:
    window = text[max(0, span[0] - 10) : min(len(text), span[1] + 10)]
    if "标高" in window or re.search(r"m(?!m)|米", raw, re.IGNORECASE):
        return True
    numbers = re.findall(r"\d+(?:\.\d+)?", raw)
    return len(numbers) == 2 and all("." in item and len(item.split(".", 1)[1]) >= 2 for item in numbers)


def _number(value: str) -> float:
    return float(str(value).replace("−", "-").replace("＋", "+").replace("±", ""))


def _member_match_is_datum(text: str, span: tuple[int, int]) -> bool:
    window = text[max(0, span[0] - 4) : min(len(text), span[1] + 5)]
    return bool(re.search(r"(?:基础|筏板|底板)(?:顶面?|底面?)", window))


def _inside_any(span: tuple[int, int], occupied: Sequence[tuple[int, int]]) -> bool:
    return any(span[0] >= left and span[1] <= right for left, right in occupied)


def _valid_bbox(value: Any) -> bool:
    return (
        isinstance(value, Sequence)
        and not isinstance(value, (str, bytes))
        and len(value) in {4, 6}
        and all(isinstance(item, (int, float)) for item in value)
    )


def _compact(value: Any) -> str:
    return re.sub(r"\s+", "", str(value or "")).replace("−", "-")


def _unique(values: Iterable[Any]) -> list[str]:
    return list(
        dict.fromkeys(str(value).strip() for value in values if str(value or "").strip())
    )


__all__ = [
    "EXTRACTOR_ID",
    "MANIFEST",
    "bind_scope",
    "bind_scope_to_rules",
    "bind_structural_scopes",
    "parse_structural_scope",
]
