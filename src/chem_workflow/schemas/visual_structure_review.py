"""Contract for the final, blinded visual structure-review gate.

This artifact records a visual comparison of source evidence against an RDKit
render.  It does not contain a writable SMILES field and therefore cannot be
used to silently alter the structural decision made by the preceding
arbitration stage.
"""

from __future__ import annotations

from typing import Any

from chem_workflow.schemas.common import artifact_schema


SCHEMA_NAME = "chem_workflow.visual_structure_review"

REVIEW_STATUS = [
    "VISUAL_REVIEW_PASS",
    "VISUAL_REVIEW_FAIL",
    "HUMAN_REVIEW_REQUIRED",
    "REVIEWER_NOT_CONFIGURED",
    "REVIEWER_SCOPE_VIOLATION",
    "REVIEWER_INVALID_OUTPUT",
    "REVIEWER_TIMEOUT",
    "REVIEWER_FAILED",
    "REVIEW_BUNDLE_INVALID",
    "RDKIT_RENDER_FAILED",
]

MATCH_FIELD: dict[str, Any] = {"type": ["boolean", "null"]}

VISUAL_REVIEW_RECORD_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "structure_id",
        "segment_id",
        "figure_id",
        "compound_label",
        "reaction_role",
        "original_crop_path",
        "structure_crop_path",
        "context_crop_path",
        "rendered_structure_path",
        "review_bundle_path",
        "scaffold_match",
        "atom_elements_match",
        "substituent_identity_match",
        "substituent_position_match",
        "bond_order_match",
        "charge_match",
        "component_count_match",
        "abbreviation_match",
        "stereo_match",
        "missing_in_render",
        "extra_in_render",
        "unexplained_differences",
        "review_status",
        "confidence",
        "evidence_refs",
        "reviewer_model",
        "prompt_version",
        "rdkit_connectivity_status",
        "rdkit_stereo_status",
        "visual_stereo_pass",
        "release_to_graph",
        "next_action",
    ],
    "properties": {
        "structure_id": {"type": "string", "minLength": 1},
        "segment_id": {"type": "string", "minLength": 1},
        "figure_id": {"type": ["string", "null"]},
        "compound_label": {"type": ["string", "null"]},
        "reaction_role": {"type": "string", "minLength": 1},
        "original_crop_path": {"type": ["string", "null"]},
        "structure_crop_path": {"type": ["string", "null"]},
        "context_crop_path": {"type": ["string", "null"]},
        "rendered_structure_path": {"type": ["string", "null"]},
        "review_bundle_path": {"type": ["string", "null"]},
        "scaffold_match": MATCH_FIELD,
        "atom_elements_match": MATCH_FIELD,
        "substituent_identity_match": MATCH_FIELD,
        "substituent_position_match": MATCH_FIELD,
        "bond_order_match": MATCH_FIELD,
        "charge_match": MATCH_FIELD,
        "component_count_match": MATCH_FIELD,
        "abbreviation_match": MATCH_FIELD,
        "stereo_match": MATCH_FIELD,
        "missing_in_render": {"type": "array", "items": {"type": "string"}},
        "extra_in_render": {"type": "array", "items": {"type": "string"}},
        "unexplained_differences": {"type": "array", "items": {"type": "string"}},
        "review_status": {"enum": REVIEW_STATUS},
        "confidence": {"type": ["number", "null"], "minimum": 0, "maximum": 1},
        "evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "reviewer_model": {"type": ["string", "null"]},
        "prompt_version": {"type": ["string", "null"]},
        "rdkit_connectivity_status": {"type": "string", "minLength": 1},
        "rdkit_stereo_status": {"type": "string", "minLength": 1},
        "visual_stereo_pass": {"type": "boolean"},
        "release_to_graph": {"type": "boolean"},
        "next_action": {"enum": ["ALLOW_REACTION_GRAPH", "RETURN_TO_STRUCTURE_ARBITRATION", "HUMAN_REVIEW_REQUIRED"]},
    },
    "additionalProperties": False,
}


VISUAL_STRUCTURE_REVIEW_SCHEMA = artifact_schema(
    SCHEMA_NAME,
    {
        "type": "object",
        "required": [
            "document_id",
            "source_validated_structures_path",
            "source_resolved_structures_path",
            "source_structure_segments_path",
            "source_crop_qc_path",
            "source_symbol_definitions_path",
            "reviewer_version",
            "renderer_backend",
            "reviewer_backend",
            "outputs",
            "reviews",
            "review_queue",
            "status_summary",
            "document_status",
        ],
        "properties": {
            "document_id": {"type": "string", "minLength": 1},
            "source_validated_structures_path": {"type": "string", "minLength": 1},
            "source_resolved_structures_path": {"type": "string", "minLength": 1},
            "source_structure_segments_path": {"type": "string", "minLength": 1},
            "source_crop_qc_path": {"type": "string", "minLength": 1},
            "source_symbol_definitions_path": {"type": ["string", "null"]},
            "reviewer_version": {"type": "string", "minLength": 1},
            "renderer_backend": {"type": "object"},
            "reviewer_backend": {"type": "object"},
            "outputs": {
                "type": "object",
                "required": ["visual_structure_review", "visual_review_queue", "review_bundles_dir", "rendered_structures_dir"],
                "properties": {
                    "visual_structure_review": {"type": "string", "minLength": 1},
                    "visual_review_queue": {"type": "string", "minLength": 1},
                    "review_bundles_dir": {"type": "string", "minLength": 1},
                    "rendered_structures_dir": {"type": "string", "minLength": 1},
                },
                "additionalProperties": False,
            },
            "reviews": {"type": "array", "items": VISUAL_REVIEW_RECORD_SCHEMA},
            "review_queue": {"type": "array", "items": {"type": "object"}},
            "status_summary": {"type": "object", "additionalProperties": {"type": "integer", "minimum": 0}},
            "document_status": {"enum": ["VISUAL_REVIEW_COMPLETE", "REVIEW_REQUIRED", "NO_ELIGIBLE_STRUCTURES", "RDKIT_RENDER_UNAVAILABLE"]},
        },
        "additionalProperties": False,
    },
)
