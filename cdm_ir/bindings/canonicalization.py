"""Column family / variant / design-segment identity.

Merge keys must not include sheet or observation IDs. An unlabeled column
cannot join a named family just because the section matches.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Mapping, Sequence

FAMILY_MARK = "ColumnFamilyMark"
TYPE_VARIANT = "ColumnTypeVariant"
DESIGN_SEGMENT = "ColumnDesignSegment"

_SCOPE_SPLIT = re.compile(r"[~～—–至到\-]+")


def normalize_member_mark(value: Any) -> str:
    return re.sub(
        r"\s+",
        "",
        unicodedata.normalize("NFKC", str(value or "")),
    ).upper()


def column_family_key(*, building_ref: str, member_mark: Any) -> str | None:
    mark = normalize_member_mark(member_mark)
    if not mark:
        return None
    return f"{building_ref}|{mark}"


def column_variant_identity(item: Mapping[str, Any]) -> dict[str, Any]:
    """Identity used to merge ColumnTypeVariant records.

    Explicitly excludes sheet_ref, view_ref, observation_ref, candidate_id.
    """

    return {
        "building_ref": str(item.get("building_ref") or ""),
        "normalized_member_mark": normalize_member_mark(item.get("member_mark")),
        "applicable_level_scope": _scope_text(item.get("level_scope") or item.get("applicable_level_scope")),
        "profile": _profile_identity(item.get("profile")),
        "material": _material_identity(item.get("material")),
        "reinforcement": _frozen(item.get("reinforcement")),
    }


def merge_column_variants(
    items: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Group observations into family / variant / conflict records.

    Rules:
    - same mark, compatible attributes, mergeable level scopes → one variant
    - same mark, different attributes, disjoint scopes → multiple variants
    - same mark, overlapping scope, conflicting attributes → conflict, no merge
    - missing mark → isolated unlabeled observation; never assigned to KZ1
    """

    unlabeled: list[dict[str, Any]] = []
    by_family: dict[str, list[Mapping[str, Any]]] = {}
    for item in items:
        family = column_family_key(
            building_ref=str(item.get("building_ref") or ""),
            member_mark=item.get("member_mark"),
        )
        if family is None:
            unlabeled.append(
                {
                    "kind": DESIGN_SEGMENT,
                    "status": "unlabeled",
                    "reason_code": "NO_OBJECT_IDENTITY",
                    "members": [dict(item)],
                    "identity": {
                        "building_ref": str(item.get("building_ref") or ""),
                        "normalized_member_mark": "",
                        "profile": _profile_identity(item.get("profile")),
                    },
                }
            )
            continue
        by_family.setdefault(family, []).append(item)

    results: list[dict[str, Any]] = list(unlabeled)
    for family, members in by_family.items():
        results.append(
            {
                "kind": FAMILY_MARK,
                "status": "family",
                "family_key": family,
                "normalized_member_mark": family.split("|", 1)[-1],
                "member_count": len(members),
            }
        )
        results.extend(_merge_family_variants(family, members))
    return results


def scopes_relationship(first: Any, second: Any) -> str:
    first_text = _scope_text(first)
    second_text = _scope_text(second)
    if not first_text or not second_text:
        return "unknown"
    if first_text == second_text:
        return "same"
    first_parts = _scope_parts(first_text)
    second_parts = _scope_parts(second_text)
    if set(first_parts) & set(second_parts):
        return "overlap"
    first_range = _numeric_scope_range(first_parts)
    second_range = _numeric_scope_range(second_parts)
    if first_range is not None and second_range is not None:
        adjacent = first_range[1] + 1 == second_range[0] or second_range[1] + 1 == first_range[0]
        if first_range[1] < second_range[0] or second_range[1] < first_range[0]:
            return "adjacent" if adjacent else "disjoint"
        return "overlap"
    if len(first_parts) == 1 and len(second_parts) == 1:
        return "disjoint"
    return "unknown"


def attributes_compatible(first: Mapping[str, Any], second: Mapping[str, Any]) -> bool:
    for key in ("profile", "material", "reinforcement"):
        left = _identity_for(key, first.get(key))
        right = _identity_for(key, second.get(key))
        if left is None or right is None:
            continue
        if left != right:
            return False
    return True


def _merge_family_variants(
    family: str,
    members: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    clusters: list[list[Mapping[str, Any]]] = []
    conflicts: list[tuple[Mapping[str, Any], Mapping[str, Any]]] = []
    for item in members:
        placed = False
        for cluster in clusters:
            relation = scopes_relationship(
                cluster[0].get("level_scope"), item.get("level_scope")
            )
            compatible = all(attributes_compatible(existing, item) for existing in cluster)
            if compatible and relation in {"same", "overlap", "adjacent", "unknown"}:
                cluster.append(item)
                placed = True
                break
            if not compatible and relation in {"same", "overlap"}:
                conflicts.append((cluster[0], item))
                placed = True
                break
            if not compatible and relation in {"disjoint", "adjacent"}:
                continue
        if not placed:
            clusters.append([item])

    results: list[dict[str, Any]] = []
    for cluster in clusters:
        identity = column_variant_identity(cluster[0])
        identity["applicable_level_scope"] = _merged_scope_text(
            item.get("level_scope") for item in cluster
        )
        results.append(
            {
                "kind": TYPE_VARIANT,
                "status": "merged" if len(cluster) > 1 else "singleton",
                "family_key": family,
                "identity": identity,
                "members": [dict(item) for item in cluster],
            }
        )
    for left, right in conflicts:
        results.append(
            {
                "kind": TYPE_VARIANT,
                "status": "conflict",
                "reason_code": "SEMANTIC_EVIDENCE_CONFLICT",
                "family_key": family,
                "identity": {
                    "normalized_member_mark": normalize_member_mark(left.get("member_mark")),
                    "overlapping_scope": _scope_text(left.get("level_scope")),
                },
                "members": [dict(left), dict(right)],
            }
        )
    return results


def _identity_for(key: str, value: Any) -> Any:
    if key == "profile":
        return _profile_identity(value)
    if key == "material":
        return _material_identity(value)
    return _frozen(value)


def _profile_identity(value: Any) -> tuple[Any, ...] | None:
    if not isinstance(value, Mapping):
        return None
    width = value.get("width_mm")
    if width is None:
        width = value.get("width")
    depth = value.get("depth_mm")
    if depth is None:
        depth = value.get("height_mm")
    if depth is None:
        depth = value.get("depth")
    if width is None and depth is None and not value.get("shape"):
        return None
    return (value.get("shape"), width, depth)


def _material_identity(value: Any) -> tuple[Any, ...] | None:
    if not isinstance(value, Mapping):
        if value in (None, ""):
            return None
        return (str(value),)
    grade = value.get("strength_grade") or value.get("grade")
    if grade in (None, ""):
        return None
    return (value.get("material") or "concrete", str(grade))


def _frozen(value: Any) -> Any:
    if isinstance(value, Mapping):
        return tuple(sorted((str(key), _frozen(item)) for key, item in value.items()))
    if isinstance(value, (list, tuple)):
        return tuple(_frozen(item) for item in value)
    return value


def _scope_text(value: Any) -> str:
    if isinstance(value, Mapping):
        for key in ("source_expression", "scope_raw", "rule_scope_raw", "text"):
            if value.get(key) not in (None, ""):
                return _normalise_scope_text(value[key])
        bottom = value.get("start_raw") or value.get("bottom_label") or value.get("start_value")
        top = value.get("end_raw") or value.get("top_label") or value.get("end_value")
        if bottom not in (None, "") and top not in (None, ""):
            return _normalise_scope_text(f"{bottom}~{top}")
        return _normalise_scope_text(bottom if bottom not in (None, "") else top)
    return _normalise_scope_text(value)


def _normalise_scope_text(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).strip()
    text = re.sub(r"\s+", "", text)
    text = text.replace("至", "~").replace("到", "~")
    text = text.replace("～", "~").replace("—", "~").replace("–", "~")
    return text.upper()


def _scope_parts(value: str) -> tuple[str, ...]:
    parts: list[str] = []
    for raw in _SCOPE_SPLIT.split(value):
        part = raw.strip("()[]（）【】,，;；:：")
        if part.startswith("第") and part.endswith("层"):
            part = part[1:]
        if part in {"屋面层", "屋面结构层", "RF", "R"}:
            part = "屋面"
        if part:
            parts.append(part)
    return tuple(parts)


def _numeric_scope_range(parts: Sequence[str]) -> tuple[float, float] | None:
    values: list[float] = []
    for part in parts:
        candidate = part.replace("标高", "").rstrip("M米层F")
        if candidate.startswith("±"):
            candidate = candidate[1:]
        if not re.fullmatch(r"[+\-]?\d+(?:\.\d+)?", candidate):
            return None
        values.append(float(candidate))
    if not values:
        return None
    return min(values), max(values)


def _merged_scope_text(scopes: Any) -> str:
    texts = [_scope_text(item) for item in scopes]
    texts = [item for item in texts if item]
    if not texts:
        return ""
    if len(set(texts)) == 1:
        return texts[0]
    return "+".join(sorted(set(texts)))
