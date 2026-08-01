from __future__ import annotations

import pytest

from chem_workflow.modules.visual_reviewer.topology_validator import topology_reference, validate_topology_review


def _topology(*, stereo: bool = False) -> dict:
    return topology_reference(
        {
            "elements": {"C": 8, "O": 1},
            "rings": [{"ring_id": "ring_1", "size": 6, "is_aromatic": True}],
            "stereo": {"has_stereo_marking": stereo, "atom_indices": [4] if stereo else []},
        }
    )


def _review(*, depiction: str = "DEPICTION_EQUIVALENT", connectivity: str = "CONNECTIVITY_VISUAL_PASS", stereo: str = "STEREO_NOT_APPLICABLE") -> dict:
    return {
        "connectivity_review_status": connectivity,
        "stereo_review_status": stereo,
        "depiction_equivalence_status": depiction,
        "mismatch_categories": [],
        "stereo_geometry_observations": [],
        "anchor_comparisons": [
            {
                "anchor_id": "anchor:component:1",
                "source_region": [1, 1, 10, 10],
                "render_region": [1, 1, 10, 10],
                "local_relationship_description": "the component retains the same atom and bond connectivity",
                "comparison_status": "MATCH",
                "confidence": 0.9,
            },
            {
                "anchor_id": "anchor:ring:ring_1",
                "source_region": [1, 1, 10, 10],
                "render_region": [1, 1, 10, 10],
                "local_relationship_description": "the six-membered ring retains the same closed ring topology and attachment environment",
                "comparison_status": "MATCH",
                "confidence": 0.9,
            },
            {
                "anchor_id": "anchor:unique-element:O",
                "source_region": [1, 1, 10, 10],
                "render_region": [1, 1, 10, 10],
                "local_relationship_description": "the unique oxygen atom retains the same local atom and bond attachment environment",
                "comparison_status": "MATCH",
                "confidence": 0.9,
            },
        ],
        "subgraph_equivalence": {
            "subgraph_equivalence_status": "NOT_APPLICABLE",
            "exchangeable_subgraph_pairs": [],
            "non_equivalent_subgraph_conflicts": [],
        },
        "mismatch_evidence": [],
    }


@pytest.mark.parametrize(
    "fixture_name,depiction,subgraph_status",
    [
        ("rotation_90", "DEPICTION_ORIENTATION_CHANGED", "NOT_APPLICABLE"),
        ("rotation_180", "DEPICTION_ORIENTATION_CHANGED", "NOT_APPLICABLE"),
        ("translation", "DEPICTION_ORIENTATION_CHANGED", "NOT_APPLICABLE"),
        ("nonchiral_mirror", "DEPICTION_ORIENTATION_CHANGED", "NOT_APPLICABLE"),
        ("main_chain_reverse", "DEPICTION_ORIENTATION_CHANGED", "NOT_APPLICABLE"),
        ("equivalent_branch_exchange", "SYMMETRIC_SUBGRAPH_EXCHANGED", "SYMMETRIC_SUBGRAPH_EXCHANGED"),
        ("symmetric_ring_exchange", "SYMMETRIC_SUBGRAPH_EXCHANGED", "SYMMETRIC_SUBGRAPH_EXCHANGED"),
        ("ring_start_changed", "DEPICTION_ORIENTATION_CHANGED", "NOT_APPLICABLE"),
        ("aromatic_kekule", "DEPICTION_EQUIVALENT", "NOT_APPLICABLE"),
        ("resonance_equivalence", "DEPICTION_EQUIVALENT", "NOT_APPLICABLE"),
        ("label_unresolved_but_visual_pass", "DEPICTION_EQUIVALENT", "NOT_APPLICABLE"),
        ("arrow_unresolved_but_visual_pass", "DEPICTION_EQUIVALENT", "NOT_APPLICABLE"),
    ],
)
def test_orientation_and_equivalent_depictions_are_valid_without_screen_direction(
    fixture_name: str, depiction: str, subgraph_status: str
) -> None:
    review = _review(depiction=depiction)
    review["subgraph_equivalence"]["subgraph_equivalence_status"] = subgraph_status
    if subgraph_status == "SYMMETRIC_SUBGRAPH_EXCHANGED":
        review["subgraph_equivalence"]["exchangeable_subgraph_pairs"] = [
            {
                "source_anchor_ids": ["anchor:component:1"],
                "render_anchor_ids": ["anchor:component:1"],
                "equivalence_basis": "same element composition, bond order, charge, and attachment environment",
            }
        ]
    result = validate_topology_review(review, topology=_topology(), stereo_expected=False)
    assert result.status == "VALID", fixture_name


@pytest.mark.parametrize(
    "fixture_name,connectivity,category",
    [
        ("uncontrolled_tautomer", "BOND_ORDER_MISMATCH", "BOND_ORDER_MISMATCH"),
        ("wrong_ring_system", "RING_TOPOLOGY_MISMATCH", "RING_TOPOLOGY_MISMATCH"),
        ("substituent_wrong_ring", "SUBSTITUENT_ATTACHMENT_MISMATCH", "SUBSTITUENT_ATTACHMENT_MISMATCH"),
        ("substituent_attachment_changed", "SUBSTITUENT_ATTACHMENT_MISMATCH", "SUBSTITUENT_ATTACHMENT_MISMATCH"),
        ("ring_relative_position_changed", "SUBSTITUENT_ATTACHMENT_MISMATCH", "SUBSTITUENT_ATTACHMENT_MISMATCH"),
        ("open_chain_to_ring", "RING_TOPOLOGY_MISMATCH", "RING_TOPOLOGY_MISMATCH"),
        ("single_ring_to_fused", "RING_TOPOLOGY_MISMATCH", "RING_TOPOLOGY_MISMATCH"),
        ("single_to_double_bond", "BOND_ORDER_MISMATCH", "BOND_ORDER_MISMATCH"),
        ("atom_type_error", "ATOM_OR_CHARGE_MISMATCH", "ATOM_OR_CHARGE_MISMATCH"),
        ("charge_error", "ATOM_OR_CHARGE_MISMATCH", "ATOM_OR_CHARGE_MISMATCH"),
    ],
)
def test_true_topology_conflicts_require_anchor_based_evidence(
    fixture_name: str, connectivity: str, category: str
) -> None:
    review = _review(connectivity=connectivity)
    review["mismatch_categories"] = [category]
    review["anchor_comparisons"][0]["comparison_status"] = "MISMATCH"
    review["anchor_comparisons"][0]["local_relationship_description"] = "the anchor has a non-equivalent bond or attachment relationship"
    review["mismatch_evidence"] = [
        {
            "mismatch_type": category,
            "source_region": [1, 1, 10, 10],
            "render_region": [1, 1, 10, 10],
            "compared_anchor_ids": ["anchor:component:1"],
            "local_relationship_description": "the anchor has a different molecular graph relationship",
            "confidence": 0.9,
        }
    ]
    result = validate_topology_review(review, topology=_topology(), stereo_expected=False)
    assert result.status == "VALID", fixture_name


def test_chiral_mirror_requires_a_separate_stereo_verdict() -> None:
    review = _review(stereo="MIRROR_DEPICTION_STEREO_RISK")
    review["stereo_geometry_observations"] = [
        {
            "anchor_id": "anchor:stereo:1",
            "status": "MISMATCH",
            "geometry_type": "WEDGE_HASH",
            "source_region": [1, 1, 10, 10],
            "render_region": [1, 1, 10, 10],
            "source_mark": "SOLID_WEDGE",
            "render_mark": "HASHED_WEDGE",
            "configuration_relation": "OPPOSITE_CONFIGURATION",
            "local_relationship_description": "the marked bond has an opposite local stereochemical relationship at the same attachment environment",
            "confidence": 0.9,
        }
    ]
    review["mismatch_categories"] = ["STEREO_MISMATCH"]
    review["mismatch_evidence"] = [
        {
            "mismatch_type": "STEREO_MISMATCH",
            "source_region": [1, 1, 10, 10],
            "render_region": [1, 1, 10, 10],
            "compared_anchor_ids": ["anchor:component:1"],
            "local_relationship_description": "the wedge bond at the stereochemical attachment has reversed handedness",
            "confidence": 0.9,
        }
    ]
    result = validate_topology_review(review, topology=_topology(stereo=True), stereo_expected=True)
    assert result.status == "VALID"


def test_stereo_visual_pass_requires_a_bound_source_and_render_geometry() -> None:
    review = _review(stereo="STEREO_VISUAL_PASS")
    missing = validate_topology_review(review, topology=_topology(stereo=True), stereo_expected=True)
    assert missing.status == "REVIEWER_INVALID_OUTPUT"
    assert "STEREO_PASS_ANCHOR_COVERAGE_REQUIRED" in missing.issues

    review["stereo_geometry_observations"] = [
        {
            "anchor_id": "anchor:stereo:1",
            "status": "CONFIRMED",
            "geometry_type": "WEDGE_HASH",
            "source_region": [1, 1, 10, 10],
            "render_region": [1, 1, 10, 10],
            "source_mark": "SOLID_WEDGE",
            "render_mark": "HASHED_WEDGE",
            "configuration_relation": "SAME_CONFIGURATION",
            "local_relationship_description": "the marked bond preserves the same local stereochemical relationship at the shared attachment environment",
            "confidence": 0.9,
        }
    ]
    confirmed = validate_topology_review(review, topology=_topology(stereo=True), stereo_expected=True)
    assert confirmed.status == "VALID"


def test_orientation_only_reason_is_rejected() -> None:
    review = _review(connectivity="SUBSTITUENT_ATTACHMENT_MISMATCH")
    review["mismatch_categories"] = ["SUBSTITUENT_ATTACHMENT_MISMATCH"]
    review["mismatch_evidence"] = [
        {
            "mismatch_type": "SUBSTITUENT_ATTACHMENT_MISMATCH",
            "source_region": [1, 1, 10, 10],
            "render_region": [1, 1, 10, 10],
            "compared_anchor_ids": ["anchor:component:1"],
            "local_relationship_description": "the substituent is on the left",
            "confidence": 0.9,
        }
    ]
    result = validate_topology_review(review, topology=_topology(), stereo_expected=False)
    assert result.status == "DEPICTION_ORIENTATION_REASON_REJECTED"


def test_connectivity_pass_requires_every_ring_anchor_to_be_explicitly_compared() -> None:
    review = _review()
    review["anchor_comparisons"] = [review["anchor_comparisons"][0]]

    result = validate_topology_review(review, topology=_topology(), stereo_expected=False)

    assert result.status == "REVIEWER_INVALID_OUTPUT"
    assert any(issue.startswith("CONNECTIVITY_PASS_ANCHOR_COVERAGE_REQUIRED") for issue in result.issues)
