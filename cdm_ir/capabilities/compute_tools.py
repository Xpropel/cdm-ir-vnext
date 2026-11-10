"""Ground-native compute exemplars. Fact-refs in, scalars and derivations out."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from cdm_ir.kernel.contracts import RecordScope, stable_id
from cdm_ir.spatial.axis_geometry import bbox, distance, is_point


MEASURE_UNIT = "mm"


def compute_executors() -> dict[str, Callable[..., Any]]:
    return {"compute.measure_distance": execute_measure_distance}


def register_compute_capabilities(registry: Any, context_factory: Any = None) -> None:
    """Register compute exemplars onto a catalog that does not yet contain them."""

    del context_factory
    from cdm_ir.capabilities.catalog import build_full_catalog

    build_full_catalog(registry, executors=compute_executors())


def execute_measure_distance(
    parameters: Mapping[str, Any], context: Any
) -> dict[str, Any]:
    first_ref = str(parameters["a"])
    second_ref = str(parameters["b"])
    allowed = set(getattr(context, "allowed_fact_refs", ()) or ())
    if first_ref not in allowed or second_ref not in allowed:
        raise PermissionError("fact refs outside allowed closure")
    index = _resolve_index(context)
    if index is None:
        raise RuntimeError("Ground index is absent; run the index command first")
    first_record = index.get(first_ref)
    second_record = index.get(second_ref)
    if first_record is None or second_record is None:
        missing = [
            ref for ref, record in ((first_ref, first_record), (second_ref, second_record))
            if record is None
        ]
        raise RuntimeError(f"named fact_ref is not in Ground: {', '.join(missing)}")
    first_point = resolve_point(first_record)
    second_point = resolve_point(second_record)
    writer = getattr(context, "writer", None)
    if writer is None:
        raise RuntimeError("Ground writer is absent for compute.measure_distance")
    measured = float(distance(first_point, second_point))
    scope = _context_scope(context) or RecordScope.from_record(first_record["scope"])
    receipt = writer.append_derivation(
        context=context,
        stable_key=stable_id("ground.derivation.distance", first_ref, second_ref),
        scope=scope,
        operation="distance",
        result=measured,
        input_refs=(first_ref, second_ref),
        parameters={"unit": MEASURE_UNIT},
    )
    return {
        "distance": measured,
        "unit": MEASURE_UNIT,
        "derivation_ref": receipt[0][0],
    }


def resolve_point(record: Mapping[str, Any]) -> tuple[float, float]:
    """One written rule: payload point, else center, else bbox center; else fail."""

    payload = _payload(record)
    value = record.get("value") if isinstance(record.get("value"), Mapping) else {}
    for container in (payload, value, record):
        if not isinstance(container, Mapping):
            continue
        for key in ("point", "center"):
            candidate = container.get(key)
            if is_point(candidate):
                return float(candidate[0]), float(candidate[1])
    for container in (payload, value, record):
        if not isinstance(container, Mapping):
            continue
        box = bbox(container.get("bbox") or container.get("extents"))
        if box is not None:
            return (box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0
    raise RuntimeError("fact has no resolvable point")


def _payload(record: Mapping[str, Any]) -> Mapping[str, Any]:
    value = record.get("value")
    if not isinstance(value, Mapping):
        return {}
    payload = value.get("payload")
    if isinstance(payload, Mapping):
        return payload
    return value


def _resolve_index(context: Any) -> Any:
    if context is None:
        return None
    return getattr(context, "index", None)


def _context_scope(context: Any) -> RecordScope | None:
    if context is None:
        return None
    scope = getattr(context, "scope", None)
    if isinstance(scope, RecordScope):
        return scope
    action = getattr(context, "action", None)
    if action is not None and isinstance(getattr(action, "scope", None), RecordScope):
        return action.scope
    return None


execute_measure_distance.capability_id = "compute.measure_distance"
execute_measure_distance.enabled = True


__all__ = [
    "MEASURE_UNIT",
    "compute_executors",
    "execute_measure_distance",
    "register_compute_capabilities",
    "resolve_point",
]
