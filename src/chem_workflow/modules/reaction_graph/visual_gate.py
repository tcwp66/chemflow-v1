"""Read-only handoff from the final visual gate to a future graph builder."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from chem_workflow.io import load_json


def _data(path: Path) -> dict[str, Any]:
    value = load_json(path)
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object: {path}")
    data = value.get("data", value)
    if not isinstance(data, dict):
        raise ValueError(f"Expected a public data object: {path}")
    return data


def released_structures_for_reaction_graph(
    *,
    validated_structures_path: Path,
    visual_structure_review_path: Path,
) -> list[dict[str, Any]]:
    """Return only structures which passed both chemistry and visual gates.

    This is intentionally a selector, not a repair/normalization function.  A
    future Reaction Graph builder receives the original validated canonical
    SMILES only after the separate visual artifact has deterministically
    approved the same ``structure_id``.
    """
    validated = _data(validated_structures_path)
    visual = _data(visual_structure_review_path)
    left_document = validated.get("document_id")
    right_document = visual.get("document_id")
    if not isinstance(left_document, str) or left_document != right_document:
        raise ValueError("Validated structures and visual review must share document_id.")
    passed = {
        str(item["structure_id"])
        for item in visual.get("reviews", [])
        if isinstance(item, dict)
        and isinstance(item.get("structure_id"), str)
        and item.get("release_to_graph") is True
        and item.get("review_status") == "VISUAL_REVIEW_PASS"
        and item.get("rdkit_connectivity_status") == "RDKIT_CONNECTIVITY_PASS"
        and (item.get("visual_stereo_pass") is True)
    }
    rows: list[dict[str, Any]] = []
    for item in validated.get("validated_structures", validated.get("structures", [])):
        if not isinstance(item, dict) or not isinstance(item.get("structure_id"), str):
            continue
        if item["structure_id"] not in passed:
            continue
        if item.get("release_connectivity") is not True or not isinstance(item.get("canonical_smiles_isomeric"), str):
            continue
        rows.append(item)
    return rows
