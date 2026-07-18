"""Evidence-safe compound identity grouping for Reaction Graph construction."""

from __future__ import annotations

from dataclasses import dataclass
from itertools import combinations
from typing import Any


@dataclass(frozen=True)
class IdentityBuildResult:
    compound_nodes: list[dict[str, Any]]
    node_by_structure_id: dict[str, str]
    relations: list[dict[str, Any]]
    conflicts: list[dict[str, Any]]
    merge_count: int


def _unique(values: list[object]) -> list[str]:
    return list(dict.fromkeys(str(item) for item in values if isinstance(item, str) and item))


def _identity_key(record: dict[str, Any]) -> tuple[str, str] | None:
    inchikey = record.get("inchikey")
    if isinstance(inchikey, str) and inchikey:
        return "INCHIKEY", inchikey
    isomeric = record.get("canonical_smiles_isomeric")
    if isinstance(isomeric, str) and isomeric:
        return "ISOMERIC_SMILES", isomeric
    return None


def _compatible_exact_identity(left: dict[str, Any], right: dict[str, Any]) -> bool:
    """Do not merge a salt/charge/component disagreement despite a bad key."""
    return (
        left.get("formal_charge") == right.get("formal_charge")
        and left.get("component_type") == right.get("component_type")
        and left.get("molecular_formula") == right.get("molecular_formula")
    )


def _formal_node(node_id: str, records: list[dict[str, Any]]) -> dict[str, Any]:
    primary = sorted(records, key=lambda item: str(item["structure_id"]))[0]
    aliases = _unique([item.get("compound_label") for item in records])
    occurrences = [
        {
            "structure_id": item["structure_id"],
            "segment_id": item.get("segment_id"),
            "compound_label": item.get("compound_label"),
            "figure_object_id": item.get("figure_object_id"),
        }
        for item in sorted(records, key=lambda item: str(item["structure_id"]))
    ]
    evidence = _unique([reference for item in records for reference in item.get("evidence_refs", [])])
    return {
        "node_id": node_id,
        "structure_id": str(primary["structure_id"]),
        "segment_id": primary.get("segment_id") if isinstance(primary.get("segment_id"), str) else None,
        "compound_label": primary.get("compound_label") if isinstance(primary.get("compound_label"), str) else None,
        "canonical_smiles_isomeric": primary.get("canonical_smiles_isomeric"),
        "canonical_smiles_connectivity": primary.get("canonical_smiles_connectivity"),
        "inchi": primary.get("inchi"),
        "inchikey": primary.get("inchikey"),
        "molecular_formula": primary.get("molecular_formula"),
        "formal_charge": primary.get("formal_charge"),
        "component_type": str(primary.get("component_type") or "NOT_EVALUATED"),
        "connectivity_status": str(primary.get("connectivity_status") or "CONNECTIVITY_NOT_EVALUATED"),
        "stereo_status": str(primary.get("stereo_status") or "STEREO_NOT_EVALUATED"),
        "visual_review_status": str(primary.get("visual_review_status") or "VISUAL_REVIEW_INCOMPLETE"),
        "symbol_status": str(primary.get("symbol_status") or "NOT_APPLICABLE"),
        "aliases": aliases,
        "source_occurrences": occurrences,
        "evidence_refs": evidence or [f"graph-node:{node_id}"],
        "node_status": "FORMAL_RELEASED",
        "release_to_export": True,
    }


def build_compound_identity_registry(records: list[dict[str, Any]]) -> IdentityBuildResult:
    """Merge only exact, evidence-approved identities; never label-match."""
    groups: list[list[dict[str, Any]]] = []
    conflicts: list[dict[str, Any]] = []
    for record in sorted(records, key=lambda item: str(item["structure_id"])):
        key = _identity_key(record)
        placed = False
        if key is not None:
            for group in groups:
                group_key = _identity_key(group[0])
                if group_key != key:
                    continue
                if all(_compatible_exact_identity(record, other) for other in group):
                    group.append(record)
                    placed = True
                    break
                conflicts.append(
                    {
                        "status": "NODE_IDENTITY_CONFLICT",
                        "structure_ids": [str(record["structure_id"]), *[str(item["structure_id"]) for item in group]],
                        "reason": "EXACT_IDENTITY_KEY_WITH_CHARGE_COMPONENT_OR_FORMULA_CONFLICT",
                        "evidence_refs": _unique([*record.get("evidence_refs", []), *[reference for item in group for reference in item.get("evidence_refs", [])]]),
                    }
                )
        if not placed:
            groups.append([record])
    nodes: list[dict[str, Any]] = []
    node_by_structure: dict[str, str] = {}
    for group in groups:
        primary_id = str(sorted(group, key=lambda item: str(item["structure_id"]))[0]["structure_id"])
        node_id = f"compound:{primary_id}"
        node = _formal_node(node_id, group)
        nodes.append(node)
        node_by_structure.update({str(item["structure_id"]): node_id for item in group})
    relations: list[dict[str, Any]] = []
    labels_to_nodes: dict[str, list[dict[str, Any]]] = {}
    for node in nodes:
        for label in node.get("aliases", []):
            if isinstance(label, str) and label:
                labels_to_nodes.setdefault(label.casefold(), []).append(node)
    for label, label_nodes in labels_to_nodes.items():
        if len(label_nodes) > 1:
            conflicts.append(
                {
                    "status": "NODE_IDENTITY_CONFLICT",
                    "structure_ids": [node["structure_id"] for node in label_nodes],
                    "reason": "SAME_COMPOUND_LABEL_DIFFERENT_FORMAL_IDENTITY",
                    "evidence_refs": _unique([reference for node in label_nodes for reference in node["evidence_refs"]]),
                    "compound_label": label,
                }
            )
    for left, right in combinations(nodes, 2):
        left_connectivity = left.get("canonical_smiles_connectivity")
        right_connectivity = right.get("canonical_smiles_connectivity")
        if not isinstance(left_connectivity, str) or left_connectivity != right_connectivity:
            continue
        if left.get("canonical_smiles_isomeric") == right.get("canonical_smiles_isomeric"):
            continue
        relations.append(
            {
                "relation_id": f"possible-connectivity:{left['node_id']}:{right['node_id']}",
                "source_id": left["node_id"],
                "target_id": right["node_id"],
                "relation_type": "POSSIBLE_SAME_CONNECTIVITY",
                "evidence_refs": _unique([*left["evidence_refs"], *right["evidence_refs"]]) or [f"possible-connectivity:{left['node_id']}:{right['node_id']}"],
                "status": "REVIEW_REQUIRED_STEREO_OR_IDENTITY",
            }
        )
        conflicts.append(
            {
                "status": "NODE_IDENTITY_CONFLICT",
                "structure_ids": [left["structure_id"], right["structure_id"]],
                "reason": "SAME_CONNECTIVITY_DIFFERENT_ISOMERIC_IDENTITY",
                "evidence_refs": _unique([*left["evidence_refs"], *right["evidence_refs"]]),
            }
        )
    return IdentityBuildResult(nodes, node_by_structure, relations, conflicts, sum(max(0, len(group) - 1) for group in groups))


class CompoundIdentityRegistry:
    """Replaceable identity-registry interface used by the graph builder."""

    def build(self, records: list[dict[str, Any]]) -> IdentityBuildResult:
        return build_compound_identity_registry(records)
