"""Global min-cost assignment for beam geometry ↔ annotations.

One-to-one singles use successive shortest paths (min-cost flow), not
greedy nearest-neighbour. Group annotations may claim many unmatched
lefts. Similar-cost ties (ratio < 1.15) stay unmatched for a closed set.
"""

from __future__ import annotations

import heapq
from typing import Any, Mapping, Sequence

from cdm_ir.bindings.models import BindingEdge


AMBIGUITY_COST_RATIO = 1.15
UNKNOWN_OPTION_ID = "unknown"
UNLABELED_REASON = "UNLABELED_MEMBER_NO_PROFILE"
AMBIGUOUS_REASON = "NEAREST_NEIGHBOR_AMBIGUOUS"
ALGORITHM = "successive_shortest_paths_then_group"

_INF = 1e100


def match_min_cost(
    edges: Sequence[BindingEdge],
    *,
    left_ids: Sequence[str],
    right_ids: Sequence[str],
    group_right: Mapping[str, bool] | None = None,
) -> dict[str, Any]:
    """Assign lefts to rights. Drop hard_ok=False. Do not nearest-pick ties."""

    lefts = [str(item) for item in left_ids]
    rights = [str(item) for item in right_ids]
    groups = _resolve_groups(edges, rights, group_right)
    viable = [edge for edge in edges if edge.hard_ok]
    by_id = {edge.edge_id: edge for edge in viable}

    single_edges = [edge for edge in viable if not groups.get(edge.right_ref, False)]
    group_edges = [edge for edge in viable if groups.get(edge.right_ref, False)]

    withheld_rights, questions = _ambiguous_single_rights(single_edges)
    withheld_lefts = _ambiguous_single_lefts(
        [edge for edge in single_edges if edge.right_ref not in withheld_rights]
    )

    assignable = [
        edge
        for edge in single_edges
        if edge.right_ref not in withheld_rights and edge.left_ref not in withheld_lefts
    ]
    matched = _successive_shortest_paths(lefts, rights, assignable)

    claimed_lefts = set(matched)
    group_matches = _claim_groups(
        group_edges,
        unmatched_lefts=[item for item in lefts if item not in claimed_lefts],
    )
    matched.update(group_matches)
    claimed_lefts = set(matched)

    unmatched_left: list[dict[str, Any]] = []
    closed_set_questions = list(questions)
    seen_questions = {item["annotation"] for item in closed_set_questions}

    for left in lefts:
        if left in claimed_lefts:
            continue
        candidates = [edge for edge in viable if edge.left_ref == left]
        singles = [edge for edge in candidates if not groups.get(edge.right_ref, False)]
        reason = UNLABELED_REASON
        if left in withheld_lefts or _similar_cost_cluster(singles):
            reason = AMBIGUOUS_REASON
            for right_ref, cluster in _group_similar_by_right(singles).items():
                if right_ref not in seen_questions:
                    closed_set_questions.append(closed_set_question(right_ref, cluster))
                    seen_questions.add(right_ref)
        elif any(edge.right_ref in withheld_rights for edge in singles):
            reason = AMBIGUOUS_REASON
        unmatched_left.append(
            {
                "id": left,
                "reason": reason,
                "alternatives": [_edge_summary(edge) for edge in _sorted_edges(candidates)],
            }
        )

    claimed_rights = {edge.right_ref for edge in matched.values()}
    unmatched_right = [item for item in rights if item not in claimed_rights]

    matches = [
        {
            "left_ref": left,
            "right_ref": edge.right_ref,
            "edge_id": edge.edge_id,
            "slot": edge.slot,
            "cost": edge.cost,
            "features": dict(edge.features),
        }
        for left, edge in sorted(matched.items(), key=lambda item: item[0])
    ]
    return {
        "algorithm": ALGORITHM,
        "matches": matches,
        "assignment": {item["left_ref"]: item["right_ref"] for item in matches},
        "unmatched_left": unmatched_left,
        "unmatched_right": unmatched_right,
        "closed_set_questions": closed_set_questions,
        "viable_edge_ids": tuple(by_id),
    }


def closed_set_question(
    annotation_id: str,
    competing_edges: Sequence[BindingEdge],
) -> dict[str, Any]:
    """Closed-set options for one annotation: competing beams plus unknown."""

    options: list[dict[str, Any]] = []
    for edge in _sorted_edges(competing_edges):
        features = dict(edge.features)
        distance = features.get("distance")
        if distance is None:
            distance = features.get("distance_normalized")
        options.append(
            {
                "id": edge.left_ref,
                "distance": distance,
                "same_axis": bool(features.get("same_axis_corridor")),
                "leader_connected": bool(features.get("leader_connected")),
            }
        )
    options.append({"id": UNKNOWN_OPTION_ID})
    return {"annotation": annotation_id, "options": options}


def _resolve_groups(
    edges: Sequence[BindingEdge],
    rights: Sequence[str],
    group_right: Mapping[str, bool] | None,
) -> dict[str, bool]:
    resolved = {str(key): bool(value) for key, value in (group_right or {}).items()}
    for edge in edges:
        resolved.setdefault(edge.right_ref, bool(edge.features.get("is_group")))
    for right in rights:
        resolved.setdefault(right, False)
    return resolved


def _ambiguous_single_rights(
    edges: Sequence[BindingEdge],
) -> tuple[set[str], list[dict[str, Any]]]:
    withheld: set[str] = set()
    questions: list[dict[str, Any]] = []
    by_right: dict[str, list[BindingEdge]] = {}
    for edge in edges:
        by_right.setdefault(edge.right_ref, []).append(edge)
    for right, items in by_right.items():
        if _unique_leader(items) is not None:
            continue
        cluster = _similar_cost_cluster(items)
        if not cluster:
            continue
        withheld.add(right)
        questions.append(closed_set_question(right, cluster))
    return withheld, questions


def _ambiguous_single_lefts(edges: Sequence[BindingEdge]) -> set[str]:
    withheld: set[str] = set()
    by_left: dict[str, list[BindingEdge]] = {}
    for edge in edges:
        by_left.setdefault(edge.left_ref, []).append(edge)
    for left, items in by_left.items():
        if _unique_leader(items) is not None:
            continue
        if _similar_cost_cluster(items):
            withheld.add(left)
    return withheld


def _claim_groups(
    edges: Sequence[BindingEdge],
    *,
    unmatched_lefts: Sequence[str],
) -> dict[str, BindingEdge]:
    unmatched = set(unmatched_lefts)
    claimed: dict[str, BindingEdge] = {}
    by_left: dict[str, list[BindingEdge]] = {}
    for edge in edges:
        if edge.left_ref in unmatched:
            by_left.setdefault(edge.left_ref, []).append(edge)
    for left, items in by_left.items():
        if _similar_cost_cluster(items) and _unique_leader(items) is None:
            continue
        claimed[left] = min(items, key=lambda edge: (edge.cost, edge.edge_id))
    return claimed


def _successive_shortest_paths(
    lefts: Sequence[str],
    rights: Sequence[str],
    edges: Sequence[BindingEdge],
) -> dict[str, BindingEdge]:
    """Min-cost assignment on the one-to-one subset (stdlib SSP + potentials)."""

    left_index = {item: index for index, item in enumerate(lefts)}
    right_index = {item: index for index, item in enumerate(rights)}
    usable = [
        edge
        for edge in edges
        if edge.left_ref in left_index and edge.right_ref in right_index
    ]
    if not usable:
        return {}

    n_left = len(lefts)
    n_right = len(rights)
    source = n_left + n_right
    sink = source + 1
    node_count = sink + 1
    graph: list[list[list[float | int]]] = [[] for _ in range(node_count)]

    def add_edge(tail: int, head: int, cap: int, cost: float) -> None:
        graph[tail].append([head, cap, cost, len(graph[head])])
        graph[head].append([tail, 0, -cost, len(graph[tail]) - 1])

    for index in range(n_left):
        add_edge(source, index, 1, 0.0)
    for index in range(n_right):
        add_edge(n_left + index, sink, 1, 0.0)
    min_cost = min(edge.cost for edge in usable)
    offset = -min_cost if min_cost < 0 else 0.0
    payload: dict[tuple[int, int], BindingEdge] = {}
    for edge in usable:
        u = left_index[edge.left_ref]
        v = right_index[edge.right_ref]
        key = (u, v)
        previous = payload.get(key)
        if previous is None or edge.cost < previous.cost:
            payload[key] = edge
    for (u, v), edge in payload.items():
        add_edge(u, n_left + v, 1, edge.cost + offset)

    potential = [0.0] * node_count
    parent: list[tuple[int, int]] = [(-1, -1)] * node_count

    def dijkstra() -> list[float]:
        dist = [_INF] * node_count
        dist[source] = 0.0
        heap: list[tuple[float, int]] = [(0.0, source)]
        while heap:
            current, node = heapq.heappop(heap)
            if current != dist[node]:
                continue
            for edge_index, item in enumerate(graph[node]):
                head, cap, cost, _rev = item
                if cap <= 0:
                    continue
                reduced = current + float(cost) + potential[node] - potential[int(head)]
                if reduced + 1e-12 < dist[int(head)]:
                    dist[int(head)] = reduced
                    parent[int(head)] = (node, edge_index)
                    heapq.heappush(heap, (reduced, int(head)))
        return dist

    for _ in range(min(n_left, n_right)):
        dist = dijkstra()
        if dist[sink] >= _INF / 2:
            break
        for node in range(node_count):
            if dist[node] < _INF / 2:
                potential[node] += dist[node]
        node = sink
        while node != source:
            prev, edge_index = parent[node]
            item = graph[prev][edge_index]
            item[1] = int(item[1]) - 1
            rev = graph[int(item[0])][int(item[3])]
            rev[1] = int(rev[1]) + 1
            node = prev

    matched: dict[str, BindingEdge] = {}
    for u in range(n_left):
        for item in graph[u]:
            head, cap, _cost, _rev = item
            if n_left <= int(head) < n_left + n_right and int(cap) == 0:
                edge = payload.get((u, int(head) - n_left))
                if edge is not None:
                    matched[lefts[u]] = edge
    return matched


def _similar_cost_cluster(edges: Sequence[BindingEdge]) -> list[BindingEdge]:
    if len(edges) < 2:
        return []
    ordered = sorted(
        edges,
        key=lambda edge: (_ambiguity_metric(edge), edge.cost, edge.edge_id),
    )
    top = ordered[:3]
    if not _costs_similar(_ambiguity_metric(top[0]), _ambiguity_metric(top[1])):
        return []
    cluster = [top[0], top[1]]
    if len(top) >= 3 and _costs_similar(_ambiguity_metric(top[0]), _ambiguity_metric(top[2])):
        cluster.append(top[2])
    return cluster


def _ambiguity_metric(edge: BindingEdge) -> float:
    """Use plan distance when present so a shared penalty floor cannot fake a tie.

    Parallel through-beams often share the same no-leader cost (~1.6). 885 mm vs
    6300 mm is not ambiguous; only the residual distance is.
    """

    distance = edge.features.get("distance")
    if isinstance(distance, (int, float)):
        return float(distance)
    return float(edge.cost)


def _costs_similar(first: float, second: float) -> bool:
    lo, hi = (first, second) if first <= second else (second, first)
    if lo <= 1e-12:
        return hi <= 1e-9
    return (hi / lo) < AMBIGUITY_COST_RATIO


def _unique_leader(edges: Sequence[BindingEdge]) -> BindingEdge | None:
    hits = [edge for edge in edges if edge.features.get("leader_connected")]
    if len(hits) == 1:
        return hits[0]
    return None


def _group_similar_by_right(
    edges: Sequence[BindingEdge],
) -> dict[str, list[BindingEdge]]:
    by_right: dict[str, list[BindingEdge]] = {}
    for edge in edges:
        by_right.setdefault(edge.right_ref, []).append(edge)
    return {
        right: cluster
        for right, items in by_right.items()
        if (cluster := _similar_cost_cluster(items))
    }


def _sorted_edges(edges: Sequence[BindingEdge]) -> list[BindingEdge]:
    return sorted(edges, key=lambda edge: (edge.cost, edge.left_ref, edge.right_ref, edge.edge_id))


def _edge_summary(edge: BindingEdge) -> dict[str, Any]:
    return {
        "edge_id": edge.edge_id,
        "left_ref": edge.left_ref,
        "right_ref": edge.right_ref,
        "cost": edge.cost,
        "leader_connected": bool(edge.features.get("leader_connected")),
    }
