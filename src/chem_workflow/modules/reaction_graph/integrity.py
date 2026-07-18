"""Non-mutating graph integrity checks and export gates."""

from __future__ import annotations

from typing import Any


def validate_graph_integrity(
    *,
    compound_nodes: list[dict[str, Any]],
    reaction_nodes: list[dict[str, Any]],
    relations: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    all_ids = {item["node_id"] for item in compound_nodes} | {item["reaction_id"] for item in reaction_nodes}
    for relation in relations:
        if relation.get("source_id") not in all_ids or relation.get("target_id") not in all_ids:
            issues.append({"code": "DANGLING_NODE_REFERENCE", "object_id": relation.get("relation_id"), "related_node_ids": [relation.get("source_id"), relation.get("target_id")], "evidence_refs": relation.get("evidence_refs", [])})
    formal_nodes = {item["node_id"] for item in compound_nodes if item.get("node_status") == "FORMAL_RELEASED" and item.get("release_to_export") is True}
    for reaction in reaction_nodes:
        participants = reaction.get("participants", [])
        reactants = [item["node_id"] for item in participants if item.get("role") == "REACTANT"]
        products = [item["node_id"] for item in participants if item.get("role") == "PRODUCT"]
        if reaction.get("export_status") == "READY_FOR_EXPORT":
            if not reactants or not products or not set(reactants + products).issubset(formal_nodes):
                issues.append({"code": "FORMAL_REACTION_PARTICIPANTS_MISSING", "object_id": reaction["reaction_id"], "related_node_ids": reactants + products, "evidence_refs": reaction.get("evidence_refs", [])})
            if reaction.get("reaction_scope") in {"MECHANISTIC", "CATALYTIC_CYCLE"}:
                issues.append({"code": "NON_EXPORTABLE_REACTION_SCOPE", "object_id": reaction["reaction_id"], "related_node_ids": [], "evidence_refs": reaction.get("evidence_refs", [])})
        if not reaction.get("evidence_refs"):
            issues.append({"code": "PROVENANCE_INCOMPLETE", "object_id": reaction["reaction_id"], "related_node_ids": [], "evidence_refs": []})
    for node in compound_nodes:
        if not node.get("evidence_refs"):
            issues.append({"code": "PROVENANCE_INCOMPLETE", "object_id": node["node_id"], "related_node_ids": [node["node_id"]], "evidence_refs": []})
    return issues


class GraphIntegrityValidator:
    """Read-only graph completeness validator; it never repairs records."""

    def validate(self, *, compound_nodes: list[dict[str, Any]], reaction_nodes: list[dict[str, Any]], relations: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return validate_graph_integrity(compound_nodes=compound_nodes, reaction_nodes=reaction_nodes, relations=relations)
