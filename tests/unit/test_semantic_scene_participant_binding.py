from __future__ import annotations

from chem_workflow.modules.reaction_graph.participant import bind_reaction_participants


def test_semantic_scene_binds_confirmed_roles_without_a_topology_arrow() -> None:
    scene = {
        "scene_kind": "SEMANTIC_SCENE",
        "provenance_ids": ["scene-evidence"],
        "semantic_role_evidence": {
            "status": "TEXT_REACTION_ROLE_CONFIRMED",
            "source_event_id": "event-1",
            "evidence_refs": ["text-evidence"],
        },
        "reactant_bindings": [
            {
                "figure_object_id": "drawn-1",
                "compound_label": "1",
                "reaction_role": "REACTANT",
                "status": "MULTIMODAL_CONFIRMED",
                "mapping_evidence": ["label-1"],
            }
        ],
        "product_bindings": [
            {
                "figure_object_id": "drawn-2",
                "compound_label": "2",
                "reaction_role": "PRODUCT",
                "status": "MULTIMODAL_CONFIRMED",
                "mapping_evidence": ["label-2"],
            }
        ],
    }
    result = bind_reaction_participants(
        validated_reaction={
            "evidence_refs": ["rdkit-reaction"],
            "reactant_structure_ids": ["structure-1"],
            "product_structure_ids": ["structure-2"],
        },
        topology=None,
        mappings_by_object={},
        formal_records_by_structure_id={
            "structure-1": {"segment_id": "segment-1", "compound_label": "1"},
            "structure-2": {"segment_id": "segment-2", "compound_label": "2"},
        },
        node_by_structure_id={"structure-1": "node-1", "structure-2": "node-2"},
        semantic_scene=scene,
    )
    assert result.placeholder_specs == []
    assert result.statuses == ["PARTICIPANT_BINDING_CONFIRMED"]
    assert {(row["node_id"], row["role"]) for row in result.participants} == {
        ("node-1", "REACTANT"),
        ("node-2", "PRODUCT"),
    }
