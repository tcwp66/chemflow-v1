from __future__ import annotations

import json

from chem_workflow.modules.reaction_graph import released_structures_for_reaction_graph


def test_graph_handoff_accepts_only_explicitly_visual_released_structure(tmp_path) -> None:
    validated_path = tmp_path / "validated.json"
    review_path = tmp_path / "visual.json"
    validated_path.write_text(
        json.dumps(
            {
                "document_id": "paper",
                "validated_structures": [
                    {"structure_id": "pass", "release_connectivity": True, "canonical_smiles_isomeric": "CCO"},
                    {"structure_id": "blocked", "release_connectivity": True, "canonical_smiles_isomeric": "CCC"},
                ],
            }
        ),
        encoding="utf-8",
    )
    review_path.write_text(
        json.dumps(
            {
                "document_id": "paper",
                "reviews": [
                    {"structure_id": "pass", "release_to_graph": True, "review_status": "VISUAL_REVIEW_PASS", "rdkit_connectivity_status": "RDKIT_CONNECTIVITY_PASS", "visual_stereo_pass": True},
                    {"structure_id": "blocked", "release_to_graph": False, "review_status": "REVIEWER_NOT_CONFIGURED", "rdkit_connectivity_status": "RDKIT_CONNECTIVITY_PASS", "visual_stereo_pass": True},
                ],
            }
        ),
        encoding="utf-8",
    )
    rows = released_structures_for_reaction_graph(
        validated_structures_path=validated_path,
        visual_structure_review_path=review_path,
    )
    assert [item["structure_id"] for item in rows] == ["pass"]
