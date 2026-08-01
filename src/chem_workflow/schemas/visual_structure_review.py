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
VISUAL_REVIEW_VALIDATION_SCHEMA_NAME = "chem_workflow.visual_review_validation"
DEPICTION_EQUIVALENCE_SCHEMA_NAME = "chem_workflow.depiction_equivalence_report"

REVIEW_STATUS = [
    "VISUAL_REVIEW_PASS",
    "VISUAL_CONNECTIVITY_PASS",
    "VISUAL_REVIEW_FAIL",
    "VISUAL_BOND_ORDER_MISMATCH",
    "VISUAL_AROMATICITY_UNRESOLVED",
    "PROGRAMMATIC_CONNECTIVITY_AUDITED",
    "HUMAN_REVIEW_REQUIRED",
    "REVIEWER_NOT_CONFIGURED",
    "REVIEWER_SCOPE_VIOLATION",
    "REVIEWER_INVALID_OUTPUT",
    "REVIEWER_TIMEOUT",
    "REVIEWER_FAILED",
    "REVIEW_BUNDLE_INVALID",
    "RDKIT_RENDER_FAILED",
    "DEPICTION_ORIENTATION_REASON_REJECTED",
]

# The reviewer returns observation-only outcomes.  The historic
# ``review_status`` remains a program-derived compatibility field for the
# Reaction Graph; it is never chosen by the reviewer.
VISUAL_OUTCOME = [
    "VISUAL_EXACT_MATCH",
    "VISUAL_CONNECTIVITY_MATCH",
    "VISUAL_STEREO_UNRESOLVED",
    "VISUAL_MISMATCH",
    "VISUAL_EVIDENCE_INSUFFICIENT",
    "PROGRAMMATIC_CONNECTIVITY_AUDITED",
    "HUMAN_REVIEW_REQUIRED",
    "NOT_REVIEWED",
]

CONNECTIVITY_REVIEW_STATUS = [
    "CONNECTIVITY_VISUAL_PASS",
    "CONNECTIVITY_MISMATCH",
    "SUBSTITUENT_ATTACHMENT_MISMATCH",
    "BOND_ORDER_MISMATCH",
    "RING_TOPOLOGY_MISMATCH",
    "ATOM_OR_CHARGE_MISMATCH",
    "CONNECTIVITY_EVIDENCE_INSUFFICIENT",
]
STEREO_REVIEW_STATUS = [
    "STEREO_VISUAL_PASS",
    "STEREO_NOT_APPLICABLE",
    "STEREO_UNRESOLVED",
    "STEREO_MISMATCH",
    "STEREO_EVIDENCE_INSUFFICIENT",
    "MIRROR_DEPICTION_STEREO_RISK",
]
DEPICTION_EQUIVALENCE_STATUS = [
    "DEPICTION_EQUIVALENT",
    "DEPICTION_ORIENTATION_CHANGED",
    "SYMMETRIC_SUBGRAPH_EXCHANGED",
    "DEPICTION_COMPARISON_UNRESOLVED",
]
VISUAL_REVIEW_VALIDATION_STATUS = [
    "NOT_VALIDATED",
    "VALID",
    "REVIEWER_INVALID_OUTPUT",
    "DEPICTION_ORIENTATION_REASON_REJECTED",
    "EVIDENCE_INSUFFICIENT",
]

OCSR_RELEASE_STATUS = [
    "SINGLE_OCSR_VISUAL_PASS",
    "SINGLE_OCSR_STEREO_UNRESOLVED",
    "SINGLE_OCSR_VISUAL_FAILED",
    "SECONDARY_MODEL_REQUIRED",
    "AI_VISION_RDKIT_VISUAL_PASS",
    "DUAL_OCSR_PASS",
    "DUAL_OCSR_CONFLICT",
    "HUMAN_REVIEW_REQUIRED",
    "NOT_EVALUATED",
]

MATCH_FIELD: dict[str, Any] = {"type": ["boolean", "null"]}
DIMENSION_STATUS = ["PASS", "MISMATCH", "UNRESOLVED", "NOT_APPLICABLE"]
AROMATICITY_STATUS = ["PASS", "MISMATCH", "AROMATICITY_UNRESOLVED", "NOT_APPLICABLE"]
SECONDARY_MODEL_REQUIREMENT = ["NOT_REQUIRED", "REQUIRED"]
SECONDARY_MODEL_STATUS = ["NOT_REQUESTED", "AVAILABLE", "UNAVAILABLE", "DISABLED_BY_POLICY", "EXECUTED", "FAILED"]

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
        "aromaticity_match",
        "charge_match",
        "component_count_match",
        "abbreviation_match",
        "stereo_match",
        "visual_skeleton_status",
        "visual_elements_status",
        "visual_substitution_positions_status",
        "visual_bond_orders_status",
        "visual_aromaticity_status",
        "visual_stereo_status",
        "programmatic_connectivity_audit",
        "source_aromaticity_observations",
        "source_anchor_observations",
        "stereo_geometry_observations",
        "semantic_evidence_assessments",
        "rdkit_audit_summary",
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
        "visual_outcome",
        "ocsr_release_status",
        "secondary_escalation_required",
        "secondary_escalation_reasons",
        "secondary_model_requirement",
        "secondary_model_status",
        "release_status",
        "connectivity_review_status",
        "stereo_review_status",
        "depiction_equivalence_status",
        "mismatch_categories",
        "anchor_comparisons",
        "subgraph_equivalence",
        "mismatch_evidence",
        "visual_review_validation_status",
        "visual_review_validation_issues",
        "visual_review_task_sha256",
        "visual_review_result_sha256",
        "source_crop_sha256",
        "rdkit_render_sha256",
        "orientation_retry_count",
        "orientation_retry_status",
        "orientation_retry_bundle_path",
        "orientation_retry_task_sha256",
        "orientation_retry_result_sha256",
        "visual_review_queue_sha256",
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
        "aromaticity_match": MATCH_FIELD,
        "charge_match": MATCH_FIELD,
        "component_count_match": MATCH_FIELD,
        "abbreviation_match": MATCH_FIELD,
        "stereo_match": MATCH_FIELD,
        "visual_skeleton_status": {"enum": DIMENSION_STATUS},
        "visual_elements_status": {"enum": DIMENSION_STATUS},
        "visual_substitution_positions_status": {"enum": DIMENSION_STATUS},
        "visual_bond_orders_status": {"enum": DIMENSION_STATUS},
        "visual_aromaticity_status": {"enum": AROMATICITY_STATUS},
        "visual_stereo_status": {"enum": DIMENSION_STATUS},
        "programmatic_connectivity_audit": {"type": "object"},
        "source_aromaticity_observations": {"type": "array", "items": {"type": "object"}},
        "source_anchor_observations": {"type": "array", "items": {"type": "object"}},
        "stereo_geometry_observations": {"type": "array", "items": {"type": "object"}},
        "semantic_evidence_assessments": {"type": "array", "items": {"type": "object"}},
        "rdkit_audit_summary": {"type": ["object", "null"]},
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
        "visual_outcome": {"enum": VISUAL_OUTCOME},
        "ocsr_release_status": {"enum": OCSR_RELEASE_STATUS},
        "secondary_escalation_required": {"type": "boolean"},
        "secondary_escalation_reasons": {"type": "array", "items": {"type": "string"}},
        "secondary_model_requirement": {"enum": SECONDARY_MODEL_REQUIREMENT},
        "secondary_model_status": {"enum": SECONDARY_MODEL_STATUS},
        "release_status": {"enum": ["RELEASED", "BLOCKED"]},
        "connectivity_review_status": {"enum": CONNECTIVITY_REVIEW_STATUS},
        "stereo_review_status": {"enum": STEREO_REVIEW_STATUS},
        "depiction_equivalence_status": {"enum": DEPICTION_EQUIVALENCE_STATUS},
        "mismatch_categories": {"type": "array", "items": {"type": "string"}},
        "anchor_comparisons": {"type": "array", "items": {"type": "object"}},
        "subgraph_equivalence": {"type": "object"},
        "mismatch_evidence": {"type": "array", "items": {"type": "object"}},
        "visual_review_validation_status": {"enum": VISUAL_REVIEW_VALIDATION_STATUS},
        "visual_review_validation_issues": {"type": "array", "items": {"type": "string"}},
        "visual_review_task_sha256": {"type": ["string", "null"]},
        "visual_review_result_sha256": {"type": ["string", "null"]},
        "source_crop_sha256": {"type": ["string", "null"]},
        "rdkit_render_sha256": {"type": ["string", "null"]},
        "orientation_retry_count": {"type": "integer", "minimum": 0, "maximum": 1},
        "orientation_retry_status": {"enum": ["NOT_REQUIRED", "RETRY_REQUESTED", "RETRY_VALID", "RETRY_EVIDENCE_INSUFFICIENT"]},
        "orientation_retry_bundle_path": {"type": ["string", "null"]},
        "orientation_retry_task_sha256": {"type": ["string", "null"]},
        "orientation_retry_result_sha256": {"type": ["string", "null"]},
        "visual_review_queue_sha256": {"type": ["string", "null"]},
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
            "source_paper_evidence_index_path",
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
            "source_paper_evidence_index_path": {"type": ["string", "null"]},
            "source_symbol_definitions_path": {"type": ["string", "null"]},
            "reviewer_version": {"type": "string", "minLength": 1},
            "renderer_backend": {"type": "object"},
            "reviewer_backend": {"type": "object"},
            "outputs": {
                "type": "object",
                "required": ["visual_structure_review", "visual_review_queue", "visual_review_validation", "depiction_equivalence_report", "review_bundles_dir", "rendered_structures_dir"],
                "properties": {
                    "visual_structure_review": {"type": "string", "minLength": 1},
                    "visual_review_queue": {"type": "string", "minLength": 1},
                    "visual_review_validation": {"type": "string", "minLength": 1},
                    "depiction_equivalence_report": {"type": "string", "minLength": 1},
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


VISUAL_REVIEW_VALIDATION_SCHEMA = artifact_schema(
    VISUAL_REVIEW_VALIDATION_SCHEMA_NAME,
    {
        "type": "object",
        "required": ["document_id", "reviewer_version", "validations"],
        "properties": {
            "document_id": {"type": "string", "minLength": 1},
            "reviewer_version": {"type": "string", "minLength": 1},
            "validations": {"type": "array", "items": {"type": "object"}},
        },
        "additionalProperties": False,
    },
)


DEPICTION_EQUIVALENCE_SCHEMA = artifact_schema(
    DEPICTION_EQUIVALENCE_SCHEMA_NAME,
    {
        "type": "object",
        "required": ["document_id", "reviewer_version", "depictions"],
        "properties": {
            "document_id": {"type": "string", "minLength": 1},
            "reviewer_version": {"type": "string", "minLength": 1},
            "depictions": {"type": "array", "items": {"type": "object"}},
        },
        "additionalProperties": False,
    },
)
