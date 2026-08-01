from __future__ import annotations

from chem_workflow.io import sha256_value
from chem_workflow.modules.event_role_identity import (
    build_event_role_identity,
    valid_event_role_identity,
)
from chem_workflow.modules.structure_segmenter.segmentation_adapter import (
    _reaction_participations,
    _role_context,
)


def test_shared_figure_object_retains_every_reaction_participation() -> None:
    topology = {
        "figure_reactions": [
            {
                "reaction_id": "scheme-2:event-I",
                "reactant_object_ids": ["object:shared"],
                "product_object_ids": ["object:p1"],
                "evidence_refs": ["arrow-I"],
            },
            {
                "reaction_id": "scheme-2:event-II",
                "reactant_object_ids": ["object:shared"],
                "product_object_ids": ["object:p2"],
                "evidence_refs": ["arrow-II"],
            },
        ],
    }

    participations = _reaction_participations(topology, "object:shared")
    reaction_id, role, label = _role_context(topology, {}, "object:shared")

    assert participations == [
        {
            "reaction_id": "scheme-2:event-I",
            "reaction_role": "reactant",
            "evidence_refs": ["arrow-I"],
        },
        {
            "reaction_id": "scheme-2:event-II",
            "reaction_role": "reactant",
            "evidence_refs": ["arrow-II"],
        },
    ]
    assert reaction_id is None
    assert role == "unknown"
    assert label is None


def test_figure_object_coordinate_identity_needs_object_bbox_and_crop_hash() -> None:
    crop_hash = sha256_value({"crop": "scheme-2-shared"})
    identity = build_event_role_identity(
        structure_id="structure:shared",
        segment_id="segment:shared",
        source_crop_sha256=crop_hash,
        sources=({
            "figure_id": "scheme-2",
            "figure_object_id": "object:shared",
            "bbox_figure": [10, 20, 120, 90],
        },),
    )

    assert identity is not None
    assert identity["identity_type"] == "FIGURE_OBJECT_COORDINATE"
    assert valid_event_role_identity(identity, source_crop_sha256=crop_hash)
