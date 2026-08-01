from __future__ import annotations

from pathlib import Path

from chem_workflow.modules.validator.rdkit_validation import RdkitChemicalValidator, RdkitValidationSettings


def _validator() -> RdkitChemicalValidator:
    return RdkitChemicalValidator(
        RdkitValidationSettings(
            resolved_structures_path=Path("resolved.json"),
            reaction_topology_path=Path("topology.json"),
            multimodal_mapping_path=Path("mapping.json"),
            chemical_semantics_path=Path("semantics.json"),
        )
    )


def test_input_gate_does_not_accept_unreviewed_ai_selection() -> None:
    status, messages = _validator()._input_gate(
        {
            "selection_source": "AI_SELECTED",
            "selected_candidate_id": "candidate-1",
            "human_review_status": "NOT_REVIEWED",
            "backrender_review_status": "BACKRENDER_REVIEW_PASS",
        },
        "CCO",
    )
    assert status == "REVIEW_NOT_COMPLETED"
    assert messages[0]["code"] == "REVIEW_NOT_COMPLETED"


def test_input_gate_admits_hash_bound_generator_candidate_for_revalidation() -> None:
    status, messages = _validator()._input_gate(
        {
            "selection_source": "AI_STRUCTURE_GENERATOR",
            "comparison_status": "SINGLE_VALID_CANDIDATE",
            "selected_candidate_id": "structure-1:AI_STRUCTURE_GENERATOR:1:abc",
            "human_review_status": "NOT_REVIEWED",
            "release_to_final": False,
        },
        "CCO",
    )
    assert status == "ACCEPTED"
    assert messages == []


def test_reaction_type_rules_do_not_infer_unknown_types() -> None:
    status, message = _validator()._reaction_type_compatibility(
        "unclassified transformation",
        {"bond_order_changes": [], "bonds_formed": [{"atoms": [0, 1]}], "bonds_broken": []},
    )
    assert status == "REACTION_TYPE_NOT_AVAILABLE"
    assert message is None


def test_hydrogenation_rule_requires_a_documented_order_decrease() -> None:
    status, message = _validator()._reaction_type_compatibility(
        "hydrogenation",
        {
            "bond_order_changes": [{"reactant_bond_type": "DOUBLE", "product_bond_type": "SINGLE"}],
            "bonds_formed": [],
            "bonds_broken": [],
        },
    )
    assert status == "REACTION_TYPE_COMPATIBLE"
    assert message is None
