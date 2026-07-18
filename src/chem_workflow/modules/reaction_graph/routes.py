"""Deterministic route extraction from already-bound Reaction Graph nodes."""

from __future__ import annotations

from collections import defaultdict, deque
from typing import Any


def _unique(values: list[object]) -> list[str]:
    return list(dict.fromkeys(str(item) for item in values if isinstance(item, str) and item))


def build_routes(reaction_nodes: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Build only formal, export-eligible multi-step routes.

    A directed cycle is a catalytic route only when all involved reactions are
    explicitly marked CATALYTIC_CYCLE.  Otherwise it remains review-required.
    """
    eligible = [item for item in reaction_nodes if item.get("export_status") == "READY_FOR_EXPORT"]
    products = {
        item["reaction_id"]: {participant["node_id"] for participant in item.get("participants", []) if participant.get("role") == "PRODUCT"}
        for item in eligible
    }
    reactants = {
        item["reaction_id"]: {participant["node_id"] for participant in item.get("participants", []) if participant.get("role") == "REACTANT"}
        for item in eligible
    }
    adjacency: dict[str, set[str]] = defaultdict(set)
    predecessor: dict[str, set[str]] = defaultdict(set)
    links: list[dict[str, Any]] = []
    by_id = {item["reaction_id"]: item for item in eligible}
    for left in eligible:
        for right in eligible:
            if left["reaction_id"] == right["reaction_id"]:
                continue
            shared = products[left["reaction_id"]] & reactants[right["reaction_id"]]
            if not shared:
                continue
            adjacency[left["reaction_id"]].add(right["reaction_id"])
            predecessor[right["reaction_id"]].add(left["reaction_id"])
            links.append(
                {
                    "relation_id": f"precedes:{left['reaction_id']}:{right['reaction_id']}",
                    "source_id": left["reaction_id"],
                    "target_id": right["reaction_id"],
                    "relation_type": "PRECEDES",
                    "evidence_refs": _unique([*left.get("evidence_refs", []), *right.get("evidence_refs", [])]),
                    "status": "ROUTE_LINK_CONFIRMED",
                }
            )
    routes: list[dict[str, Any]] = []
    emitted: set[tuple[str, ...]] = set()
    starts = sorted(item["reaction_id"] for item in eligible if not predecessor[item["reaction_id"]])
    for start in starts:
        path = [start]
        current = start
        while len(adjacency[current]) == 1:
            next_id = next(iter(adjacency[current]))
            if next_id in path:
                break
            path.append(next_id)
            current = next_id
        if len(path) < 2 or tuple(path) in emitted:
            continue
        emitted.add(tuple(path))
        node_in = reactants[path[0]]
        node_out = products[path[-1]]
        intermediate = set().union(*(products[item] for item in path[:-1])) & set().union(*(reactants[item] for item in path[1:]))
        branch = any(len(adjacency[item]) > 1 or len(predecessor[item]) > 1 for item in path)
        route_nodes = [by_id[item] for item in path]
        routes.append(
            {
                "route_id": f"route:{len(routes) + 1:04d}",
                "ordered_reaction_ids": path,
                "start_node_ids": sorted(node_in - intermediate),
                "intermediate_node_ids": sorted(intermediate),
                "end_node_ids": sorted(node_out - intermediate),
                "route_type": "BRANCHED" if branch else "LINEAR",
                "evidence_refs": _unique([reference for item in route_nodes for reference in item.get("evidence_refs", [])]),
                "status": "ROUTE_CONFIRMED",
            }
        )
    remaining = {item["reaction_id"] for item in eligible} - {reaction_id for route in routes for reaction_id in route["ordered_reaction_ids"]}
    while remaining:
        seed = sorted(remaining)[0]
        component: set[str] = set()
        queue = deque([seed])
        while queue:
            current = queue.popleft()
            if current in component:
                continue
            component.add(current)
            queue.extend(adjacency[current])
            queue.extend(predecessor[current])
        remaining -= component
        if len(component) < 2:
            continue
        scope_ok = all(by_id[item].get("reaction_scope") == "CATALYTIC_CYCLE" for item in component)
        ordered = sorted(component)
        routes.append(
            {
                "route_id": f"route:{len(routes) + 1:04d}",
                "ordered_reaction_ids": ordered,
                "start_node_ids": [],
                "intermediate_node_ids": sorted(set().union(*(reactants[item] | products[item] for item in component))),
                "end_node_ids": [],
                "route_type": "CATALYTIC_CYCLE" if scope_ok else "REVIEW_REQUIRED",
                "evidence_refs": _unique([reference for item in ordered for reference in by_id[item].get("evidence_refs", [])]),
                "status": "CATALYTIC_CYCLE_CONFIRMED" if scope_ok else "UNEXPLAINED_GRAPH_CYCLE",
            }
        )
    return routes, links


class RouteBuilder:
    """Replaceable multi-step route builder over released graph identities."""

    def build(self, reaction_nodes: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        return build_routes(reaction_nodes)
